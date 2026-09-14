"""Subscription-backed Codex coding turns within a fixed Docker boundary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .codex_coding import CodingUnavailable, InvalidCodingHandoff, coding_schema, validate_coding_result
from edara.errors import ArtifactValidationError
from .container_execution import DockerExperimentExecutor, file_manifest
from .contracts import canonical_json_bytes
from .experiment_cycle import _d_directory
from .store_v2 import StateStoreError, _checked_path


class DockerCodingExecutor(DockerExperimentExecutor):
    def __init__(self, *, subscription_directory: Path, https_proxy=None, **kwargs):
        super().__init__(**kwargs)
        self.subscription_directory = _d_directory(subscription_directory)
        from .codex_container_worker import validate_proxy_url
        self.https_proxy = validate_proxy_url(https_proxy)

    def _profile(self, directories):
        auth = self.subscription_directory
        for directory in directories:
            if auth == directory or auth in directory.parents or directory in auth.parents:
                raise StateStoreError('Subscription cache must be separate from code, inputs and outputs.')
        if {p.name for p in auth.iterdir()} != {'auth.json'}:
            raise StateStoreError('Coding subscription cache must contain only explicitly prepared auth.json.')
        _checked_path(auth / 'auth.json')
        if not (auth / 'auth.json').is_file():
            raise StateStoreError('Coding subscription login is missing.')
        profile = dict(schema_version='edara.coding-container-profile/v1', network='bridge',
                       subscription_directory=str(auth))
        if self.https_proxy is not None:
            profile['https_proxy'] = self.https_proxy
        return profile

    def execute(self, **kwargs):
        if kwargs.get('kind') != 'trial':
            raise StateStoreError('A coding container cannot be used for formal experiment execution.')
        return super().execute(**kwargs)


class ContainerCodex:
    def __init__(self, executor: DockerCodingExecutor):
        self.executor = executor

    def turn(self, *, directory: Path, bundle: dict, previous: dict | None = None):
        grouped = 'measurement_plan' in bundle
        root = _d_directory(directory, create=True)
        request = dict(bundle=bundle, previous=previous)
        if self.executor.https_proxy is not None:
            request['https_proxy'] = self.executor.https_proxy
        encoded = canonical_json_bytes(request)
        saved = root / 'request.json'
        if saved.exists() and saved.read_bytes() != encoded:
            raise StateStoreError('Cannot reinterpret a coding turn with different inputs.')
        saved.write_bytes(encoded)
        source = _d_directory(root / 'entry', create=True)
        content = {'request.json': encoded, 'schema.json': canonical_json_bytes(coding_schema(grouped=grouped,contract=bundle.get('coding_contract'))),
                   'worker.py': Path(__file__).with_name('codex_container_worker.py').read_bytes()}
        for name, data in content.items():
            path = source / name
            if path.exists() and path.read_bytes() != data:
                raise StateStoreError('Frozen coding entry or request changed.')
            path.write_bytes(data)
        from .isolated_experiment import prepare_input_snapshot
        inputs = prepare_input_snapshot(bundle['resource_preparation'], root / 'inputs',
            image=bundle.get('experiment_image'), environment=bundle.get('environment'))
        from .container_execution import _save
        attempts_path = root / 'connection-attempts.json'
        attempts = json.loads(attempts_path.read_bytes()) if attempts_path.exists() else []
        login_sha = hashlib.sha256((self.executor.subscription_directory / 'auth.json').read_bytes()).hexdigest()
        if attempts and attempts[-1].get('failure') == 'coding_authentication_required':
            if attempts[-1]['login_sha256'] == login_sha:
                raise CodingUnavailable('coding_authentication_required',
                    'Update the explicitly configured subscription login, then resume this pending coding turn.')
            attempts.append(dict(directory='retry-'+str(len(attempts)), login_sha256=login_sha))
        elif attempts and attempts[-1].get('failure') == 'coding_model_capacity':
            attempts.append(dict(directory='retry-'+str(len(attempts)), login_sha256=login_sha))
        elif not attempts:
            attempts.append(dict(directory='operation', login_sha256=login_sha))
        _save(attempts_path, attempts)
        operation = root / attempts[-1]['directory']
        record = self.executor.execute(operation_directory=operation,
            operation_id='codex-turn-' + hashlib.sha256(encoded).hexdigest()[:24]
                         + (':retry-'+str(len(attempts)-1) if len(attempts)>1 else ''),
            source_directory=source, source_files=file_manifest(source), input_directory=inputs,
            entrypoint='worker.py', arguments=[], kind='trial', card_sha256=bundle['execution_card_sha256'])
        if record['state'] != 'removed':
            raise CodingUnavailable('coding_operation_active', 'Coding container remains active; resume collects it without a replacement.')
        # Keep every operation and its actual logs; credential fingerprints stay local.
        history = []
        for attempt in attempts:
            directory = root / attempt['directory']
            history.append(dict(directory=attempt['directory'],
                operation=json.loads((directory/'operation.json').read_bytes()),
                logs={name:(directory/'outputs'/name).read_text(encoding='utf-8',errors='replace')
                      for name in ('events.jsonl','stderr.log') if (directory/'outputs'/name).is_file()}))
        _save(root/'operation-history.json', dict(schema_version='edara.coding-operations/v1', operations=history))
        for name in ('events.jsonl', 'stderr.log'):
            path = _checked_path(operation / 'outputs' / name)
            if path.is_file():
                (root / name).write_bytes(path.read_bytes())
        delivered = _checked_path(operation / 'outputs' / 'response.json')
        if record['result']['exit_code'] != 0 or not delivered.is_file():
            logs = '\n'.join(history[-1]['logs'].values())
            if ('refresh token was already used' in logs or 'refresh_token_reused' in logs
                    or 'Please log out and sign in again' in logs):
                attempts[-1]['failure'] = 'coding_authentication_required'
                _save(attempts_path, attempts)
                raise CodingUnavailable('coding_authentication_required',
                    'Subscription authentication failed; the coding request, code and trials are retained.')
            if 'Selected model is at capacity' in logs:
                attempts[-1]['failure'] = 'coding_model_capacity'
                _save(attempts_path, attempts)
                raise CodingUnavailable('coding_model_capacity',
                    'The coding provider is at capacity; the failed operation is retained and resume will retry '
                    'only this coding turn in a new container operation.')
            raise StateStoreError('Coding container did not complete; preserve its logs and partial output.')
        response = root / 'response.json'
        response.write_bytes(delivered.read_bytes())
        raw_text = response.read_text(encoding='utf-8')
        try:
            return validate_coding_result(json.loads(raw_text), grouped=grouped)
        except (json.JSONDecodeError, ArtifactValidationError, StateStoreError) as error:
            raise InvalidCodingHandoff(str(error), raw_text) from error
