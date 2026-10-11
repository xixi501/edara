"""Explicit, task-frozen opt-in for literature-conditioned two-candidate ideation."""
from copy import deepcopy
import json

from .store_v2 import ObjectRef, StateStoreError
from .resources import exact

CONFIG = 'edara.condition-aware-proposal-config/v1'
LEGACY_SKILL_VERSION = 'condition-aware-v1'
SKILL_VERSION = 'condition-aware-v2'
SKILL_VERSIONS = {LEGACY_SKILL_VERSION, SKILL_VERSION}


def validate_config(value):
    exact(value, {'schema_version', 'delivery', 'requirements'}, 'Condition-aware Proposal config')
    if value['schema_version'] != CONFIG or value['delivery'] != 'research_proposal':
        raise StateStoreError('Condition-aware Proposal requires the research_proposal delivery boundary.')
    requirements = value['requirements']
    if (not isinstance(requirements, list) or not requirements
            or any(not isinstance(item, str) or not item.strip() for item in requirements)):
        raise StateStoreError('Condition-aware Proposal requires explicit delivery requirements.')
    return deepcopy(value)


def effective(view):
    root = view.get('task', 'root')
    if root is None:
        return None
    raw = view.read_blob(ObjectRef.parse(root['config_capsule']))
    config = json.loads(raw) if raw.lstrip().startswith(b'{') else {}
    return None if 'condition_aware_proposal' not in config else validate_config(config['condition_aware_proposal'])
