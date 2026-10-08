"""Select scientific-result consumers at the event's fixed state snapshot."""
import json
from .store_v2 import ObjectRef, StateStoreError

LEGACY = 'proposal-evidence-routing/v1'
JOINT = 'proposal-evidence-routing/v2'


def validate(value):
    if value not in {LEGACY, JOINT}:
        raise StateStoreError('Unsupported Proposal consumer contract.')
    return value


def effective(view, *, cutoff=None):
    from .resume_state import current
    implementation = current(view)
    if implementation is not None and (cutoff is None or
            view.version_sequence('resume_implementation', 'current') <= cutoff):
        return validate(implementation['proposal_consumer'])
    from .stage_checkpoints import continuation_refs
    for _, ref in continuation_refs(view, **({'cutoff':cutoff} if cutoff is not None else {})):
        value = view.continuation_metadata(ref).get('repair', {}).get('consumer_contract')
        if value is not None:
            return validate(value)
    root = view.get('task', 'root')
    if root is None:
        return LEGACY
    raw = view.read_blob(ObjectRef.parse(root['config_capsule']))
    config = json.loads(raw) if raw.lstrip().startswith(b'{') else {}
    return validate(config.get('proposal_consumer', LEGACY))


def joint(view):
    return effective(view) == JOINT
