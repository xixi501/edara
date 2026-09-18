import json

import pytest

import api_research_fixture as fixture
from edara.agent.model_budget_state import ModelBudgetExceeded
from edara.agent.network_state import NetworkBudgetExceeded
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.run_control import remaining_budget, run_model_cost, run_usage, subject_request_reservation
from edara.agent.store_v2 import ObjectRef
from edara.agent.subject_api import SubjectCallFailure, SubjectCallJournal, SubjectCallResult, build_collection_request
from edara.agent.task_state import read_task_root


def request_for(store, subject, *, replicate=0):
    return build_collection_request(source_state_ref=store.head().as_dict(),
        execution_card_sha256='a' * 64, item_id='case', condition_id='independent',
        replicate=replicate, agent_id='observer', round=0, port='subject-a',
        model_identity=subject.identity, messages=[dict(role='user', content='Estimate the observed value.')],
        parameters=dict(max_tokens=128, temperature=0, json_mode=True, request_options={}))


def test_subject_reservations_settle_once_and_unknown_calls_stay_reserved(tmp_path):
    with fixture.open_store(tmp_path/'run') as store:
        loop, _, subject, _ = fixture.setup(store, tmp_path/'tectonic.exe')
        try:
            journal = SubjectCallJournal(ResearchWorkspaceV2(store, input_refs=[]))
            request = request_for(store, subject)
            reserved = subject_request_reservation(store.view(), request)
            record = journal.prepare(request)
            assert run_usage(store.view())['calls'] == 1
            assert run_model_cost(store.view()) == reserved['cost_microusd']
            assert journal.prepare(dict(request, source_state_ref=store.head().as_dict())) == record
            record = journal.dispatch(record)
            record = journal.receive(record, result=SubjectCallResult(b'{"response": "0.25"}', '0.25',
                dict(input_tokens=3, output_tokens=2, cost_microusd=7, model_calls=1), {}))
            assert run_usage(store.view())['input_tokens'] == 3
            assert run_model_cost(store.view()) == 7
            assert journal.prepare(request) == record
            assert run_usage(store.view())['calls'] == 1
            second = journal.dispatch(journal.prepare(request_for(store, subject, replicate=1)))
            journal.receive(second, failure=SubjectCallFailure('Unknown delivery', status='uncertain',
                usage={}, receipt={}))
            usage = run_usage(store.view())
            assert usage['calls'] == usage['network_requests'] == 2
            assert usage['input_tokens'] == 3 + reserved['input_tokens']
            assert run_model_cost(store.view()) == 7 + reserved['cost_microusd']
            ceiling = read_task_root(store.view())['hard_budget']['max_cost_microusd']
            assert remaining_budget(store.view())['cost_microusd'] == ceiling - 7 - reserved['cost_microusd']
        finally:
            loop.research_context.close()


@pytest.mark.parametrize('field,limit,exception', [
    ('max_model_calls', 1, ModelBudgetExceeded),
    ('max_input_tokens', 1, ModelBudgetExceeded),
    ('max_output_tokens', 1, ModelBudgetExceeded),
    ('max_cost_microusd', 1, ModelBudgetExceeded),
    ('max_network_requests', 0, NetworkBudgetExceeded),
])
def test_subject_requests_stop_before_exceeding_run_budget(tmp_path, monkeypatch, field, limit, exception):
    initialize = fixture.initialize_task

    def initialize_limited(store, root):
        if field == 'max_network_requests':
            from edara.agent.contracts import canonical_json_bytes
            from edara.agent.task_state import CAPSULE_SCHEMA
            config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
            config['control']['limits'][field] = limit
            root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        else:
            root['hard_budget'][field] = limit
        initialize(store, root)

    monkeypatch.setattr(fixture, 'initialize_task', initialize_limited)
    with fixture.open_store(tmp_path/'run') as store:
        loop, _, subject, _ = fixture.setup(store, tmp_path/'tectonic.exe')
        try:
            journal = SubjectCallJournal(ResearchWorkspaceV2(store, input_refs=[]))
            if field == 'max_model_calls':
                journal.prepare(request_for(store, subject))
            count = len(store.view().references('subject_calls'))
            with pytest.raises(exception, match='budget is exhausted'):
                journal.prepare(request_for(store, subject, replicate=1))
            assert len(store.view().references('subject_calls')) == count
            assert not subject.calls
        finally:
            loop.research_context.close()
