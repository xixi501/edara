"""Synthetic protocol cases; no provider or historical run is opened."""
import pytest

from edara.agent.proposal_response_protocol import (
    classify_delivery, make_response_task, STAGE_REMEDIES, MAX_TOTAL_REMEDIES)
from edara.agent.store_v2 import StateStoreError


@pytest.mark.parametrize('finish,content,reasoning,kind', [
    ('length', '', 32768, 'reasoning_only_truncated'),
    ('length', '{', 100, 'text_truncated'),
    ('length', '', None, 'empty_truncated'),
    ('stop', '', 100, 'final_missing'),
    ('stop', '{}', None, 'complete'),
])
def test_delivery_classification_keeps_unknown_usage(finish, content, reasoning, kind):
    raw = dict(choices=[dict(finish_reason=finish, message=dict(content=content))],
               usage=dict(completion_tokens_details=dict(reasoning_tokens=reasoning)))
    assert classify_delivery(raw) == dict(kind=kind, reasoning_tokens=reasoning)
    assert classify_delivery(raw, uncertain=True)['kind'] == 'send_uncertain'


def test_fixed_tasks_cannot_create_unbounded_retry_ids():
    task = dict(package_id='a'*64, task_id='h2', attempt=1,
                hypothesis_set_sha256='b'*64, candidate_sha256='c'*64)
    assert make_response_task(**task)['task_id'] == 'h2'
    for change in (dict(task_id='h3'), dict(attempt=2), dict(candidate_sha256=None)):
        with pytest.raises(StateStoreError):
            make_response_task(**dict(task, **change))
    assert STAGE_REMEDIES['comparison'] == 7
    assert sum(STAGE_REMEDIES.values()) == MAX_TOTAL_REMEDIES == 10
