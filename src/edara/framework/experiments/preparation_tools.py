"""Typed preparation tools owned by the existing implementation delegation."""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..execution.context import require_job
from .acquisition import AcquisitionService, archive_files, preparation_policy
from .effects import EffectService
from .environment import EnvironmentService


class Search(Contract):
    provider: Literal['github', 'huggingface', 'pypi']
    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100, strict=True)


class FetchFile(Contract):
    url: str
    purpose: str = Field(min_length=3)
    visibility: tuple[Literal['worker', 'executor', 'subject', 'evaluator'], ...] = ('executor',)
    expected_sha256: str | None = None
    max_bytes: int | None = Field(default=None, gt=0, strict=True)
    media_type: str = 'application/octet-stream'
    license_basis: str = 'unknown'
    source_version: str | None = None


class FetchRepository(Contract):
    url: str
    ref: str = Field(min_length=1)
    purpose: str = Field(min_length=3)
    visibility: tuple[Literal['worker', 'executor'], ...] = ('worker',)
    include_submodules: bool = False
    include_lfs: bool = False


class Inspect(Contract):
    resource_id: str
    archive_path: str | None = None
    list_archive: bool = False
    offset: int = Field(default=0, ge=0, strict=True)
    max_chars: int = Field(default=16000, gt=0, le=64000, strict=True)


class ProbeEnvironment(Contract):
    image_reference: str = Field(min_length=1)


class ResolveDependencies(Contract):
    requirements: tuple[str, ...] = Field(min_length=1)
    target_probe_effect_id: str


class PrepareEnvironment(Contract):
    image_reference: str
    plan_version_id: str | None = None
    materials: tuple[dict, ...] = Field(default=(), description='Frozen resource_id/path items; extract and strip_root are optional. Paths are mounted below /opt/edara/materials/.')
    files: dict[str, str] = Field(default_factory=dict, description='Build text files below /opt/edara/code/.')
    commands: tuple[tuple[str, ...], ...] = Field(default=(), description='Explicit argv commands run only inside the network-disabled build container, cwd /opt/edara.')
    imports: tuple[str, ...] = ()
    gpu_devices: tuple[str, ...] = ()
    limits: dict = Field(default_factory=dict)
    expected_files: tuple[str, ...] = ()


class ReadLog(Contract):
    effect_id: str
    max_chars: int = Field(default=16000, gt=0, le=64000, strict=True)


TOOLS = {'search': Search, 'inspect': Inspect, 'fetch_file': FetchFile, 'fetch_repository': FetchRepository,
         'probe_environment': ProbeEnvironment, 'resolve_dependencies': ResolveDependencies,
         'prepare_environment': PrepareEnvironment, 'read_log': ReadLog}


def tool_schemas():
    return {name: model.model_json_schema() for name, model in TOOLS.items()}


class PreparationTools:
    def __init__(self, db, *, backend=None, transport=None, root=None):
        self.db, self.conn, self.backend = db, db.conn, backend
        self.root = Path(root) if root else Path(db.path).resolve().parent / 'experiment-assets'
        self.acquisition = AcquisitionService(self.conn, self.root, transport=transport)

    @contextmanager
    def _backend_for(self, job_id):
        from .bindings import effective_config
        from .backend import backend_for
        config = effective_config(self.conn, job_id=job_id)
        if self.backend is not None:
            if config.get('mode', 'fake') != 'fake':
                raise FrameworkError('mode_mismatch', 'Injected preparation backends are fixture-only')
            yield self.backend
            return
        selected = config.get('experiment')
        if not selected:
            raise FrameworkError('experiment_backend_required', 'Select an authorized compute environment')
        backend = backend_for(self.conn, self.root, selected)
        try:
            yield backend
        finally:
            backend.close()

    def _receipt(self, job_id, identity, *, python_probe=False):
        effects = EffectService(self.conn)
        effect = effects.get(identity)
        if not effect:
            raise FrameworkError('effect_missing', identity)
        definition = effect['definition']
        program = effect['request'].get('program', {})
        if definition['kind'] in {'docker', 'local_process'} and program.get('task_kind') != 'environment':
            raise FrameworkError('preparation_scope_required', 'Preparation cannot read experimental or scoring result logs')
        if python_probe:
            from .preparation_backend import PYTHON_PROBE_SCRIPT
            from .local_backend import PYTHON_PROBE_SCRIPT as LOCAL_PYTHON_PROBE_SCRIPT
            expected_script = LOCAL_PYTHON_PROBE_SCRIPT if definition['kind'] == 'local_process' else PYTHON_PROBE_SCRIPT
            if (definition['kind'] not in {'docker', 'local_process'} or program.get('node_id') != 'python-target'
                    or program.get('files') != {'probe.py': expected_script}
                    or program.get('entrypoint') != 'probe.py'):
                raise FrameworkError('environment_target_required', 'Target platform needs the exact system-produced probe')
        # The next preparation step is a new consumer of the same immutable
        # effect, not a new operation or a repeated probe.
        effects.prepare(identity, job_id=job_id, **definition)
        proof = effects.receipt(identity, job_id=job_id)
        if python_probe:
            target = proof['result'].get('output') or {}
            if (proof['result'].get('status') != 'succeeded' or not isinstance(target, dict)
                    or not program.get('image_id') or target.get('actual_image_id') != program['image_id']):
                raise FrameworkError('environment_target_required', 'Interpreter probe did not succeed with its exact image binding')
        return proof

    def execute(self, job_id, action, parameters):
        if action not in TOOLS:
            raise FrameworkError('preparation_tool_invalid', 'Unknown preparation action')
        args = TOOLS[action].model_validate(parameters).model_dump(mode='json')
        policy, context = preparation_policy(self.conn, job_id)
        if action == 'search':
            return self.acquisition.search(job_id, **args)
        if action == 'fetch_file':
            return self.acquisition.fetch(job_id, **args)
        if action == 'fetch_repository':
            return self.acquisition.repository(job_id, **args)
        if action == 'inspect':
            resource = self.acquisition.resources.get(args['resource_id'])
            raw = self.acquisition.resources.read(args['resource_id'], 'executor')
            if args['archive_path'] or args['list_archive']:
                files = archive_files(raw, max_bytes=policy.max_storage_bytes, max_entries=policy.max_archive_entries)
                if args['list_archive']:
                    names = sorted(files)
                    selected = names[args['offset']:args['offset'] + 200]
                    return {'resource_id': args['resource_id'], 'files': [{'archive_path': name, 'bytes': len(files[name])} for name in selected],
                            'total_files': len(names), 'next_offset': args['offset'] + 200 if len(names) > args['offset'] + 200 else None}
                if args['archive_path'] not in files:
                    raise FrameworkError('resource_path_missing', 'Select an exact path from the saved repository snapshot')
                raw = files[args['archive_path']]
            try:
                text = raw.decode('utf8')
            except UnicodeDecodeError as error:
                raise FrameworkError('resource_not_text', 'Selected material is binary; use a declared data reader in the sandbox') from error
            start, limit = args['offset'], args['max_chars']
            return {'resource_id': args['resource_id'], 'sha256': resource['sha256'], 'archive_path': args['archive_path'],
                    'text': text[start:start + limit], 'offset': start, 'next_offset': start + limit if len(text) > start + limit else None,
                    'total_chars': len(text), 'source_text_is_untrusted': True}
        if action == 'probe_environment':
            with self._backend_for(job_id) as backend:
                result = backend.probe_python(job_id, args['image_reference'])
            proof = EffectService(self.conn).receipt(result['effect_id'], job_id=job_id)
            if proof['result'] != result or result.get('status') != 'succeeded':
                raise FrameworkError('environment_probe_failed', 'Target interpreter probe has no successful receipt')
            return result
        if action == 'resolve_dependencies':
            proof = self._receipt(job_id, args['target_probe_effect_id'], python_probe=True)
            result = proof['result']
            target = result.get('output') or {}
            if result.get('status') != 'succeeded' or not isinstance(target, dict) or not target.get('target_tags') or not target.get('marker_environment'):
                raise FrameworkError('environment_target_required', 'Dependency resolution requires a successful target interpreter probe')
            return self.acquisition.dependencies(job_id, requirements=args['requirements'], target_tags=target['target_tags'],
                                                 marker_environment=target['marker_environment']) | {'target_probe_effect_id': args['target_probe_effect_id']}
        if action == 'prepare_environment':
            with self._backend_for(job_id) as backend:
                return EnvironmentService(self.conn, self.root).prepare_recipe(job_id, args, backend=backend)
        proof = self._receipt(job_id, args['effect_id'])
        result = proof['result']
        logs = {key: result[key] for key in ('stdout', 'stderr', 'build_log', 'diagnostic') if key in result}
        text = json.dumps(logs, ensure_ascii=False)
        return {'effect_id': args['effect_id'], 'status': result['status'], 'text': text[:args['max_chars']],
                'truncated': len(text) > args['max_chars'], 'raw_id': proof['raw_id']}
