"""Later experiment generations retain the actual origin of a linked method."""
from copy import deepcopy

import pytest

from edara.agent import research_history
from edara.agent.research_revision import _current_linked_producer
from edara.agent.store_v2 import StateStoreError


CURRENT = dict(candidate_sha256='c' * 64, method_sha256='2' * 64,
               experiment_plan_sha256='e' * 64)


def producer(name, *, prior_method='a' * 64, experiment='b' * 64):
    return dict(invocation_id=name, capability_id='proposal.design.revise',
        execution_status='completed',
        input_versions={'method_sha256': [prior_method]},
        output_bindings=dict(revised_candidate_sha256=CURRENT['candidate_sha256'],
            revised_method_sha256=CURRENT['method_sha256'], revised_experiment_sha256=experiment))


def test_expanded_experiment_uses_unique_method_origin_without_reusing_old_experiment(monkeypatch):
    origin = producer('introduce-method')
    later_experiment = dict(invocation_id='expand-again', capability_id='proposal.experiment.design',
        execution_status='completed', input_versions={'method_sha256': [CURRENT['method_sha256']]},
        output_bindings={'experiment_plan_sha256': CURRENT['experiment_plan_sha256']})
    monkeypatch.setattr(research_history, 'execution_provenance', lambda view: [origin, later_experiment])
    inputs = deepcopy(CURRENT)
    assert _current_linked_producer(object(), inputs) is origin
    assert inputs == CURRENT
    assert origin['output_bindings']['revised_experiment_sha256'] != inputs['experiment_plan_sha256']


def test_later_linked_copy_does_not_become_a_second_method_origin(monkeypatch):
    origin = producer('introduce-method')
    copied = producer('copy-method', prior_method=CURRENT['method_sha256'], experiment='d' * 64)
    monkeypatch.setattr(research_history, 'execution_provenance', lambda view: [copied, origin])
    assert _current_linked_producer(object(), CURRENT) is origin
    monkeypatch.setattr(research_history, 'execution_provenance', lambda view: [copied])
    assert _current_linked_producer(object(), CURRENT) is None


def test_distinct_introductions_of_the_same_method_are_not_chosen_by_recency(monkeypatch):
    first = producer('first-introduction')
    second = producer('second-introduction', prior_method='f' * 64, experiment='d' * 64)
    monkeypatch.setattr(research_history, 'execution_provenance', lambda view: [first, second])
    with pytest.raises(StateStoreError, match='ambiguous producing executions'):
        _current_linked_producer(object(), CURRENT)
