"""Audited image acquisition and isolated environment build on Docker backends."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import tarfile
import time

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest

PYTHON_PROBE_SCRIPT = "import json,sys\nfrom pip._vendor.packaging.tags import sys_tags\nfrom pip._vendor.packaging.markers import default_environment\njson.dump({'target_tags':[str(x) for x in sys_tags()],'marker_environment':default_environment(),'actual_image_id':json.load(open(sys.argv[1]))['image_id']},open(sys.argv[2],'w'))\n"


def _authority(backend, job_id):
    from .acquisition import preparation_policy
    policy, context = preparation_policy(backend.conn, job_id)
    backend.effects.initialize()
    return policy, context


def _original(backend, identity, job_id, request):
    effect = backend.effects.get(identity)
    if effect and effect['result']:
        # A later preparation tool step is a new consumer, not a replacement
        # operation. Register its continuation before returning the original raw.
        backend.effects.prepare(identity, job_id=job_id, **effect['definition'])
        result = backend.effects.receipt(identity, job_id=job_id, request=request)['result']
        if result['status'] != 'succeeded':
            raise FrameworkError(result.get('error_code', 'environment_prepare_failed'), result.get('reason', 'Original preparation failed'))
        return result
    return None


def _quote(backend, seconds):
    from .backend import quote_compute
    value = quote_compute(backend.config.model_dump(mode='json') | {'limits': backend.limits.model_dump(mode='json')},
                          timeout_seconds=seconds)
    if value['status'] != 'quoted':
        raise FrameworkError('resource_compute_pricing_missing', value['reason'])
    return value['cost_bound_microusd']


def _meter(backend, elapsed):
    rate = backend.config.cost_per_hour_microusd or 0
    return 0 if not rate else None if elapsed is None else math.ceil(rate * elapsed / 3600)


def prepare_image(backend, job_id, image_ref, *, max_bytes, quote_microusd=0):
    policy, context = _authority(backend, job_id)
    if (not policy.public_sources or not isinstance(image_ref, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@-]+', image_ref)):
        raise FrameworkError('resource_not_authorized', 'Image needs an authorized public registry reference')
    if type(max_bytes) is not int or not 0 < max_bytes <= policy.max_item_bytes:
        raise FrameworkError('resource_capacity_exceeded', 'Image exceeds its single-object allowance')
    from .acquisition import AcquisitionService
    acquisition = AcquisitionService(backend.conn, backend.root)
    first = image_ref.split('/')[0]
    registry = first if '/' in image_ref and ('.' in first or ':' in first or first == 'localhost') else 'registry-1.docker.io'
    acquisition._url('https://' + registry + '/v2/', policy)
    request = {'protocol': 'preparation-acquire/v1', 'operation': 'image', 'image_ref': image_ref,
               'max_bytes': max_bytes, 'authority': digest(policy.model_dump(mode='json')),
               'backend_config_sha256': digest(backend.config.model_dump(mode='json'))}
    identity = 'image-acquire-' + digest(request)[:40]
    previous = _original(backend, identity, job_id, request)
    if previous:
        return previous
    effect = backend.effects.prepare(identity, job_id=job_id, kind='environment_prepare', request=request,
                                     quote_microusd=max(quote_microusd, _quote(backend, policy.timeout_seconds)))
    resolution = next((x['image_resolution'] for x in effect['observations'] if 'image_resolution' in x), None)
    captured = next((x['acquired_image'] for x in effect['observations'] if 'acquired_image' in x), None)
    if captured:
        backend.effects.capture(identity, captured, cost_microusd=_meter(backend, captured.get('elapsed_seconds')))
        return captured
    if not effect['attempts']:
        used, pending, stored = acquisition._usage(context['execution_id'])
        if used + pending + max_bytes > policy.max_download_bytes or stored + max_bytes > policy.max_storage_bytes:
            raise FrameworkError('resource_capacity_exceeded', 'Image would exceed the cumulative preparation allowance')
        backend.effects.claim(identity, job_id=job_id)
    if resolution is None:
        if effect['intents']:
            raise FrameworkError('outcome_unknown', 'Original image resolution or acquisition needs observation')
        if '@sha256:' in image_ref:
            pinned = image_ref
        else:
            metadata = backend.client.inspect_distribution(image_ref, auth_config={})
            checksum = metadata.get('Descriptor', {}).get('digest', '')
            if not re.fullmatch(r'sha256:[0-9a-f]{64}', checksum):
                raise FrameworkError('environment_image_unresolved', 'Registry did not provide an immutable image digest')
            repository = image_ref.rsplit(':', 1)[0] if ':' in image_ref.rsplit('/', 1)[-1] else image_ref
            pinned = repository + '@' + checksum
        resolution = {'pinned_reference': pinned}
        backend.effects.observe(identity, {'image_resolution': resolution})
    pinned = resolution['pinned_reference']
    if any(x['action'] == 'create' for x in effect['intents']):
        # No reliable terminal observation was saved: never issue a second pull.
        raise FrameworkError('outcome_unknown', 'Original image pull has no confirmed completion')
    backend.effects.intent(identity, 'create', job_id=job_id)
    started, progress, transferred = time.monotonic(), {}, 0
    try:
        for message in backend.client.pull(pinned, stream=True, decode=True, auth_config={}):
            if time.monotonic() - started > policy.timeout_seconds:
                raise FrameworkError('environment_prepare_timeout', 'Image acquisition exceeded its time allowance')
            if message.get('error'):
                failure = {'status': 'failed', 'effect_id': identity, 'error_code': 'environment_image_pull_failed',
                           'reason': str(message['error']), 'elapsed_seconds': time.monotonic() - started}
                backend.effects.capture(identity, failure, cost_microusd=_meter(backend, failure['elapsed_seconds']))
                raise FrameworkError('environment_image_pull_failed', failure['reason'])
            # Count download progress deltas, not extraction progress a second time.
            if message.get('status') == 'Downloading':
                layer = message.get('id', '')
                current = int(message.get('progressDetail', {}).get('current', 0))
                delta = max(0, current - progress.get(layer, 0)); progress[layer] = max(current, progress.get(layer, 0))
                transferred += delta
                backend.effects.observe(identity, {'transfer_bytes': delta, 'layer': layer, 'current': current})
                if transferred > max_bytes:
                    raise FrameworkError('resource_capacity_exceeded', 'Image download exceeds its frozen allowance')
        image = backend.client.inspect_image(pinned)
        if image.get('Os') != 'linux' or not re.fullmatch(r'sha256:[0-9a-f]{64}', image.get('Id', '')):
            raise FrameworkError('environment_image_invalid', 'A resolved Linux image is required')
        _, _, stored = acquisition._usage(context['execution_id'])
        if stored + image.get('Size', 0) > policy.max_storage_bytes:
            raise FrameworkError('resource_capacity_exceeded', 'Resolved image exceeds storage allowance')
        result = {'status': 'succeeded', 'effect_id': identity, 'image_id': image['Id'],
                  'pinned_reference': pinned, 'repo_digests': image.get('RepoDigests', []),
                  'size_bytes': image.get('Size'), 'download_bytes': transferred, 'elapsed_seconds': time.monotonic() - started}
        backend.effects.observe(identity, {'acquired_image': result})
        backend.effects.capture(identity, result, cost_microusd=_meter(backend, result['elapsed_seconds']))
        return result
    except BaseException as error:
        if not backend.effects.get(identity)['raw']:
            backend.effects.fail_unknown(identity, type(error).__name__)
        raise


def _tar(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        for name, raw in sorted(files.items()):
            item = tarfile.TarInfo(name); item.size = len(raw); item.mode = 0o444
            archive.addfile(item, io.BytesIO(raw))
    return stream.getvalue()


def build_environment(backend, job_id, recipe, materials):
    from .backend import DockerBackend, safe_relative, Limits
    policy, context = _authority(backend, job_id)
    recipe = json.loads(canonical(recipe))
    base = recipe.get('base_image_id')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', base or ''):
        raise FrameworkError('environment_image_unresolved', 'Build recipe needs an acquired immutable base image')
    files = {}
    for name, data in materials.items():
        safe_relative(name); files['materials/' + name] = base64.b64decode(data, validate=True)
    for name, text in recipe.get('files', {}).items():
        safe_relative(name); files['code/' + name] = text.encode('utf-8')
    if sum(len(v) for v in files.values()) > policy.max_storage_bytes:
        raise FrameworkError('resource_capacity_exceeded', 'Build inputs exceed storage allowance')
    commands = recipe.get('commands', [])
    if not isinstance(commands, list) or any(not isinstance(cmd, list) or not cmd
            or any(not isinstance(x, str) or '\x00' in x for x in cmd) for cmd in commands):
        raise FrameworkError('environment_recipe_invalid', 'Build commands must be explicit argv arrays')
    limits = Limits.model_validate(recipe.get('limits', backend.limits.model_dump(mode='json')))
    if any(getattr(limits, key) > getattr(backend.limits, key) for key in Limits.model_fields):
        raise FrameworkError('environment_limit_exceeded', 'Build exceeds frozen compute limits')
    if not float(limits.cpus).is_integer():
        raise FrameworkError('environment_build_cpu_bound', 'Docker image builds need an explicit whole-CPU allocation')
    request = {'protocol': 'environment-build/v1', 'recipe': recipe,
               'materials': {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
               'backend_config_sha256': digest(backend.config.model_dump(mode='json'))}
    identity = 'environment-build-' + digest(request)[:40]
    previous = _original(backend, identity, job_id, request)
    if previous:
        return previous
    effect = backend.effects.prepare(identity, job_id=job_id, kind='environment_prepare', request=request,
                                     quote_microusd=_quote(backend, limits.timeout_seconds))
    if not effect['attempts']:
        backend.effects.claim(identity, job_id=job_id)
    tag = 'edara-preparation:' + digest(request)[:40]
    labels = {'edara.build_effect_id': identity, 'edara.build_request_sha256': digest(request)}
    built = next((x['built_image'] for x in effect['observations'] if 'built_image' in x), None)
    if not built and any(x['action'] == 'create' for x in effect['intents']):
        from docker.errors import NotFound
        try:
            image = backend.client.inspect_image(tag)
        except NotFound as error:
            raise FrameworkError('outcome_unknown', 'Observe the original image build; do not submit it again') from error
        if not all(image.get('Config', {}).get('Labels', {}).get(k) == v for k, v in labels.items()):
            raise FrameworkError('environment_identity_conflict', 'Existing build image has another recipe')
        built = {'image_id': image['Id'], 'size_bytes': image.get('Size', 0)}
    if not built:
        dockerfile = ['FROM ' + base, 'ENV PIP_CONFIG_FILE=/dev/null PIP_DISABLE_PIP_VERSION_CHECK=1', 'WORKDIR /opt/edara']
        if any(k.startswith('materials/') for k in files): dockerfile.append('COPY materials/ /opt/edara/materials/')
        if any(k.startswith('code/') for k in files): dockerfile.append('COPY code/ /opt/edara/code/')
        dockerfile.extend('RUN ' + json.dumps(cmd) for cmd in commands)
        files['Dockerfile'] = ('\n'.join(dockerfile) + '\n').encode()
        backend.effects.intent(identity, 'create', job_id=job_id)
        started, size, index = time.monotonic(), 0, 0
        try:
            for item in backend.client.build(fileobj=io.BytesIO(_tar(files)), custom_context=True, tag=tag,
                    dockerfile='Dockerfile', network_mode='none', pull=False, decode=True, rm=True,
                    forcerm=True, labels=labels, timeout=limits.timeout_seconds, use_config_proxy=False,
                    container_limits={'memory': limits.memory_bytes, 'memswap': limits.memory_bytes,
                                      'cpushares': max(2, int(limits.cpus * 1024)),
                                      'cpusetcpus': ','.join(str(i) for i in range(int(limits.cpus)))}):
                raw = canonical(item); size += len(raw.encode()); index += 1
                if size > limits.output_bytes or time.monotonic() - started > limits.timeout_seconds:
                    raise FrameworkError('environment_prepare_timeout', 'Build exceeded its time or log allowance')
                backend.effects.observe(identity, {'build_message': item, 'index': index})
                if item.get('error'):
                    result = {'status': 'failed', 'effect_id': identity, 'error_code': 'environment_build_failed',
                              'reason': str(item['error']), 'installation_verified': False}
                    result['build_elapsed_seconds'] = time.monotonic() - started
                    backend.effects.capture(identity, result, cost_microusd=_meter(backend, result['build_elapsed_seconds']))
                    raise FrameworkError('environment_build_failed', result['reason'])
            image = backend.client.inspect_image(tag)
            if not all(image.get('Config', {}).get('Labels', {}).get(k) == v for k, v in labels.items()):
                raise FrameworkError('environment_identity_conflict', 'Build result does not bind the frozen recipe')
            built = {'image_id': image['Id'], 'size_bytes': image.get('Size', 0), 'build_elapsed_seconds': time.monotonic() - started}
            backend.effects.observe(identity, {'built_image': built})
        except BaseException as error:
            if not backend.effects.get(identity)['raw']:
                backend.effects.fail_unknown(identity, type(error).__name__)
            raise
    from .acquisition import AcquisitionService
    _, _, stored = AcquisitionService(backend.conn, backend.root)._usage(context['execution_id'])
    if built.get('size_bytes') is not None and stored + built['size_bytes'] > policy.max_storage_bytes:
        failure = {'status': 'failed', 'effect_id': identity, 'error_code': 'resource_capacity_exceeded',
                   'reason': 'Built image exceeds the remaining preparation storage allowance',
                   'installation_verified': False, 'image_id': built['image_id'], 'size_bytes': built['size_bytes']}
        backend.effects.capture(identity, failure, cost_microusd=_meter(backend, built.get('build_elapsed_seconds')))
        raise FrameworkError('resource_capacity_exceeded', failure['reason'])
    environment_id = 'environment-' + digest([request, built['image_id']])
    config = backend.config.model_dump(mode='json') | {'image_id': built['image_id'], 'environment_id': environment_id,
        'limits': backend.limits.model_dump(mode='json')}
    verifier = DockerBackend(backend.conn, backend.root, config, client=backend.client)
    imports = recipe.get('imports', [])
    if not isinstance(imports, list) or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*', name) for name in imports):
        raise FrameworkError('environment_recipe_invalid', 'Imports must be explicit module names')
    expected_files = recipe.get('expected_files', [])
    if not isinstance(expected_files, list) or any(not isinstance(path, str) for path in expected_files):
        raise FrameworkError('environment_recipe_invalid', 'Expected files must be relative paths under /opt/edara')
    for path in expected_files:
        safe_relative(path)
    script = "import importlib,json,sys\nfrom pathlib import Path\nrequest=json.load(open(sys.argv[1]))\nfor name in request['imports']: importlib.import_module(name)\nfor name in request['expected_files']:\n p=Path('/opt/edara')/name\n if not p.is_file():raise RuntimeError('missing_expected_file:'+name)\njson.dump({'imports':request['imports'],'expected_files':request['expected_files'],'installation_verified':True},open(sys.argv[2],'w'))\n"
    check = verifier.run(job_id, {'commitment_id': identity, 'node_id': 'installation-check', 'task_kind': 'environment',
        'environment_id': environment_id, 'image_id': built['image_id'], 'files': {'check.py': script}, 'entrypoint': 'check.py',
        'input_data': {'imports': imports, 'expected_files': expected_files, 'build_request_sha256': digest(request)}, 'limits': limits.model_dump(mode='json'),
        'gpu_devices': recipe.get('gpu_devices', [])})
    if check['status'] != 'succeeded' or not (check.get('output') or {}).get('installation_verified'):
        failure = {'status': 'failed', 'effect_id': identity, 'error_code': 'environment_smoke_failed',
                   'reason': 'Original installation smoke failed', 'verification_effect_id': check['effect_id'],
                   'installation_verified': False}
        backend.effects.capture(identity, failure, cost_microusd=_meter(backend, built.get('build_elapsed_seconds')))
        raise FrameworkError('environment_smoke_failed', failure['reason'])
    result = {'status': 'succeeded', 'effect_id': identity, 'image_id': built['image_id'], 'environment_id': environment_id,
        'installation_verified': True, 'verification_effect_id': check['effect_id'], 'input_binding': recipe.get('input_binding'),
        'size_bytes': built.get('size_bytes'), 'build_elapsed_seconds': built.get('build_elapsed_seconds'),
        'build_log': [x['build_message'] for x in backend.effects.get(identity)['observations'] if 'build_message' in x]}
    backend.effects.capture(identity, result, cost_microusd=_meter(backend, result['build_elapsed_seconds']))
    return result


def probe_python(backend, job_id, image_ref):
    from .backend import DockerBackend
    policy, _ = _authority(backend, job_id)
    acquired = prepare_image(backend, job_id, image_ref, max_bytes=policy.max_item_bytes)
    config = backend.config.model_dump(mode='json') | {'image_id': acquired['image_id'],
        'environment_id': 'python-probe-' + digest(acquired['image_id'])[:24], 'limits': backend.limits.model_dump(mode='json')}
    child = DockerBackend(backend.conn, backend.root, config, client=backend.client)
    result = child.run(job_id, {'commitment_id': acquired['effect_id'], 'node_id': 'python-target', 'task_kind': 'environment',
        'environment_id': config['environment_id'], 'image_id': acquired['image_id'], 'files': {'probe.py': PYTHON_PROBE_SCRIPT},
        'entrypoint': 'probe.py', 'input_data': {'image_id': acquired['image_id']}})
    if result['status'] != 'succeeded' or not (result.get('output') or {}).get('target_tags'):
        raise FrameworkError('environment_python_probe_failed', 'Target image lacks a working Python/pip platform probe')
    # The result remains an actual Docker effect envelope; consumers use output.
    return result


def probe_resources(backend, job_id):
    from .backend import validate_experiment_config
    _authority(backend, job_id)
    configuration = backend.config.model_dump(mode='json') | {'limits': backend.limits.model_dump(mode='json'),
        'dependency_bytes_limit': backend.dependency_bytes_limit}
    if backend.dependency_environment_id:
        configuration['dependency_environment_id'] = backend.dependency_environment_id
    configuration = validate_experiment_config(configuration)
    request = {'protocol': 'compute-probe/v1', 'backend_config_sha256': digest(configuration),
               'gpu_devices': list(backend.config.gpu_devices)}
    identity = 'compute-probe-' + digest(request)[:40]
    prior = _original(backend, identity, job_id, request)
    if prior:
        return prior
    effect = backend.effects.prepare(identity, job_id=job_id, kind='environment_probe', request=request)
    if not effect['attempts']:
        backend.effects.claim(identity, job_id=job_id)
    info = backend.client.info()
    capabilities = {k: v for k, v in {'cpus': info.get('NCPU'), 'memory_bytes': info.get('MemTotal')}.items() if v is not None}
    verification = None
    if backend.config.gpu_devices:
        script = "import csv,io,json,subprocess,sys\np=subprocess.run(['nvidia-smi','--query-gpu=uuid,memory.total,driver_version','--format=csv,noheader,nounits'],check=True,capture_output=True,text=True,timeout=20)\ngpus=[{'id':r[0].strip(),'memory_bytes':int(r[1].strip())*1024*1024,'driver':r[2].strip()} for r in csv.reader(io.StringIO(p.stdout))]\njson.dump({'gpu_devices':gpus},open(sys.argv[2],'w'))\n"
        verification = backend.run(job_id, {'commitment_id': identity, 'node_id': 'gpu-probe', 'task_kind': 'environment',
            'environment_id': backend.config.environment_id, 'image_id': backend.config.image_id,
            'files': {'probe.py': script}, 'entrypoint': 'probe.py', 'input_data': {},
            'gpu_devices': list(backend.config.gpu_devices)})
        if verification['status'] != 'succeeded' or not isinstance((verification.get('output') or {}).get('gpu_devices'), list):
            raise FrameworkError('resource_gpu_unavailable', 'Authorized devices failed their actual container probe')
        devices = verification['output']['gpu_devices']
        if len(devices) != len(backend.config.gpu_devices):
            raise FrameworkError('resource_gpu_unavailable', 'Observed GPU count differs from the authorized selection')
        capabilities.update(gpu_devices=devices, gpu_count=len(devices), gpu_memory_bytes=min(d['memory_bytes'] for d in devices))
    else:
        capabilities['gpu_count'] = 0
    result = {'status': 'succeeded', 'effect_id': identity, 'config_sha256': request['backend_config_sha256'],
              'capabilities': capabilities, 'verification_effect_id': verification['effect_id'] if verification else None}
    backend.effects.capture(identity, result, cost_microusd=0)
    return result
