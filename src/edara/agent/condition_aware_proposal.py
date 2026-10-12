"""Explicit, task-frozen opt-in for literature-conditioned two-candidate ideation."""
from copy import deepcopy
import json

from .store_v2 import ObjectRef, StateStoreError
from .resources import exact

CONFIG = 'edara.condition-aware-proposal-config/v1'
CONFIG_V2 = 'edara.condition-aware-proposal-config/v2'
LEGACY_SKILL_VERSION = 'condition-aware-v1'
SKILL_VERSION = 'condition-aware-v2'
COMPOSITION_SKILL_VERSION = 'condition-aware-v3'
SKILL_VERSIONS = {LEGACY_SKILL_VERSION, SKILL_VERSION, COMPOSITION_SKILL_VERSION}


def validate_config(value):
    exact(value, {'schema_version', 'delivery', 'requirements'}, 'Condition-aware Proposal config')
    if value['schema_version'] not in {CONFIG, CONFIG_V2} or value['delivery'] != 'research_proposal':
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


def composition_enabled(view):
    """New scientific semantics require the explicitly frozen v2 profile."""
    if not hasattr(view, 'get'):
        return False
    config = effective(view)
    return config is not None and config['schema_version'] == CONFIG_V2


def composition_port(port):
    config = getattr(port, 'condition_aware_proposal', None)
    return config is not None and config['schema_version'] == CONFIG_V2
