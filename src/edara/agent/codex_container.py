"""Subscription-backed Codex coding turns within a fixed Docker boundary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .codex_coding import InvalidCodingHandoff, coding_schema, validate_coding_result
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
        content = {'request.json': encoded, 'schema.json': canonical_json_bytes(coding_schema(grouped=grouped)),
                   'worker.py': Path(__file__).with_name('codex_container_worker.py').read_bytes()}
        for name, data in content.items():
            path = source / name
            if path.exists() and path.read_bytes() != data:
                raise StateStoreError('Frozen coding entry or request changed.')
            path.write_bytes(data)
        from .isolated_experiment import prepare_input_snapshot
        inputs = prepare_input_snapshot(bundle['resource_preparation'], root / 'inputs',
            image=bundle.get('experiment_image'), environment=bundle.get('environment'))
        operation = root / 'operation'
        record = self.executor.execute(operation_directory=operation,
            operation_id='codex-turn-' + hashlib.sha256(encoded).hexdigest()[:24],
            source_directory=source, source_files=file_manifest(source), input_directory=inputs,
            entrypoint='worker.py', arguments=[], kind='trial', card_sha256=bundle['execution_card_sha256'])
        if record['state'] != 'removed':
            raise StateStoreError('Coding container remains active; do not start a replacement.')
        for name in ('response.json', 'events.jsonl', 'stderr.log'):
            path = _checked_path(operation / 'outputs' / name)
            if path.is_file():
                (root / name).write_bytes(path.read_bytes())
        response = root / 'response.json'
        if record['result']['exit_code'] != 0 or not response.is_file():
            raise StateStoreError('Coding container did not complete; preserve its logs and partial output.')
        raw_text = response.read_text(encoding='utf-8')
        try:
            return validate_coding_result(json.loads(raw_text), grouped=grouped)
        except (json.JSONDecodeError, ArtifactValidationError, StateStoreError) as error:
            raise InvalidCodingHandoff(str(error), raw_text) from error
