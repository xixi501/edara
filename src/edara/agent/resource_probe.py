"""Explicit resource probes; no discovery of credentials or implicit downloads."""
import json
from pathlib import Path
from . import resources
from .store_v2 import StateStoreError


def probe(view, resource_id, *, checked_at, executor=None):
    d = resources.get(view, 'resources', resource_id)
    if d is None or d['kind'] != 'environment':
        return resources.local_probe(view, resource_id, checked_at=checked_at)
    from .task_state import read_task_root
    from .store_v2 import ObjectRef
    root = read_task_root(view)
    if not root['permission_ceiling'].get('external_execution'):
        raise StateStoreError('Environment verification exceeds the original permission ceiling.')
    if not resources.permitted(view, resource_id, 'read', require_verified=False):
        raise StateStoreError('Environment verification requires an explicit read grant.')
    config = json.loads(view.read_blob(ObjectRef.parse(root['config_capsule'])))
    analysis = config.get('analysis', {})
    container = analysis.get('container', {})
    if d['locator'] != container.get('image') or d['identity'] != d['locator']:
        raise StateStoreError('Environment probe must use the original approved pinned image.')
    if executor is None:
        from .container_execution import DockerExperimentExecutor
        executor = DockerExperimentExecutor(**{**container, 'executable': Path(container['executable']),
                                              'timeout_seconds': analysis['timeout_seconds']})
    if executor.image != d['locator']:
        raise StateStoreError('Environment probe executor image differs.')
    # Inspect only: absence yields a resource question, never an implicit pull.
    result = executor._docker('image', 'inspect', d['locator'], check=False)
    images = json.loads(result.stdout) if result.returncode == 0 else []
    checks = dict(exists=len(images) == 1, identity_matches=False)
    if len(images) == 1:
        image = images[0]
        checks['image_id'] = image['Id']
        checks['identity_matches'] = (d['locator'] in image.get('RepoDigests', [])
                                      or d['locator'] == image['Id'])
    return dict(resource_id=resource_id,
                declaration_sha256=view.reference('resources', resource_id).sha256,
                verified=bool(checks['exists'] and checks['identity_matches']),
                checks=checks, checked_at=checked_at)
