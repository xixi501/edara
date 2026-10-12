"""Source-bound mechanical completion of an authorized output regeneration."""
from .store_v2 import digest

RULE = 'unique-context-reencode-action/v1'


def eligible(view, plan, actions):
    from .resume_state import current, CONTINUATION_CONTRACT
    from .context_regeneration_encoding import available, CAPABILITY
    row = current(view)
    if (row is None or row.get('continuation_contract') != CONTINUATION_CONTRACT
            or 'agent/context_reencoding_action.py' not in row['package_sources']
            or len(actions) != 1 or actions[0]['action_type'] != 'context_management'
            or actions[0]['capability_id'] != CAPABILITY):
        return False
    ref = view.reference('context_plans', digest(plan))
    return ref is not None and available(view, ref)
