"""The prospective transform upgrades a verified wrapper, never its science."""
from copy import deepcopy
import json
import pytest

from edara.agent import context_regeneration_encoding as encoding
from edara.agent.context_encoding import capsule_body
from edara.agent.research_memory import ContextBudgetExceeded
from edara.agent.store_v2 import StateRef, digest
from test_context_regeneration_encoding import oversized_snapshot


def test_explicit_outer_object_upgrade_preserves_complete_science_and_old_transform():
    snapshot = oversized_snapshot()
    original = deepcopy(snapshot)
    state = StateRef('fixture', 2, 'c'*64)
    old = encoding.reencode(snapshot, state_ref=state, input_limit=100000)
    new = encoding.reencode(snapshot, state_ref=state, input_limit=100000, transform=encoding.TRANSFORM_V2)
    assert snapshot == original
    assert isinstance(capsule_body(old)['query'], str)
    expected = capsule_body(snapshot)
    expected['query'] = json.loads(expected['query'])
    assert capsule_body(new) == expected
    assert new['messages'][0] == old['messages'][0]
    assert new['required_ids'] == old['required_ids']


def test_upgrade_overflow_retains_the_actual_attempt_instead_of_rerendering():
    snapshot = oversized_snapshot()
    state = StateRef('fixture', 2, 'c'*64)
    full = encoding.reencode(snapshot, state_ref=state, input_limit=100000, transform=encoding.TRANSFORM_V2)
    with pytest.raises(ContextBudgetExceeded) as failure:
        encoding.reencode(snapshot, state_ref=state, input_limit=200, transform=encoding.TRANSFORM_V2)
    attempted = failure.value.management['snapshot']
    assert attempted['messages'] == full['messages']
    assert attempted['token_count'] == full['token_count']
    assert failure.value.management['capacity_diagnostic']['input_limit'] == 200
    assert failure.value.management['capacity_diagnostic']['messages_sha256'] == digest(full['messages'])
