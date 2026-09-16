from edara.agent.research_progress import strategy_stagnated


class _View:
    def __init__(self, *, evidence, decisions, nodes):
        self._collections = {
            'evidence': evidence,
            'turn_decisions': decisions,
        }
        self.plan = {'nodes': nodes}

    def references(self, collection):
        return tuple(
            (str(index), item)
            for index, item in enumerate(self._collections[collection])
        )

    @staticmethod
    def read_object(reference):
        return reference


def _decision(index):
    return {
        'source_state_ref': {'sequence': index},
        'policy_decision': {'decision_type': 'plan_delta'},
        'selected_action': {'action_type': 'propose_plan_delta'},
    }


def test_plan_only_recovery_loop_is_detected(monkeypatch):
    view = _View(
        evidence=[{'status': 'invalidated'}],
        decisions=[_decision(index) for index in range(3)],
        nodes=[],
    )
    monkeypatch.setattr(
        'edara.agent.plan_state.read_plan',
        lambda _view: view.plan,
    )
    assert strategy_stagnated(view)


def test_ready_rebuild_or_active_evidence_is_not_stagnation(monkeypatch):
    decisions = [_decision(index) for index in range(3)]
    view = _View(
        evidence=[{'status': 'invalidated'}],
        decisions=decisions,
        nodes=[{
            'state': 'ready',
            'capability_id': 'evidence.relation.review',
        }],
    )
    monkeypatch.setattr(
        'edara.agent.plan_state.read_plan',
        lambda _view: view.plan,
    )
    assert not strategy_stagnated(view)

    view = _View(
        evidence=[{'status': 'active'}],
        decisions=decisions,
        nodes=[],
    )
    assert not strategy_stagnated(view)


def test_repeated_query_plan_cycles_are_stagnation_even_with_active_evidence(monkeypatch):
    decisions = [
        _decision(index)
        for index in range(6)
    ]
    for index, item in enumerate(decisions):
        item['selected_action']['action_type'] = (
            'propose_plan_delta' if index % 2 == 0 else 'execute_skill'
        )
        item['selected_action']['capability_id'] = 'literature.query.plan'
    view = _View(
        evidence=[{'status': 'active'}],
        decisions=decisions,
        nodes=[],
    )
    monkeypatch.setattr(
        'edara.agent.plan_state.read_plan',
        lambda _view: view.plan,
    )
    assert strategy_stagnated(view)
