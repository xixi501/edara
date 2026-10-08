"""Managed context transfers preserve captured calls across automatic recovery."""
import hashlib
import json
from itertools import repeat

import pytest
import control_fixture as f
from test_agent_context_list_batches import choose_batch, truncate_first
from test_agent_review_context import prepare_review, attach, accepted
from test_agent_research_context import create, spans
from edara.agent import model_recovery as recovery
from edara.agent.context_list_batches import frontier
from edara.agent.context_management import pending_plans
from edara.agent.execution_state import read_skill_executions
from edara.agent.model_budget_state import model_budget_usage
from edara.agent.research_context import NativeResearchContext
from edara.agent.store_v2 import ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.errors import LLMError


def automatic(monkeypatch):
    original = f.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['model_call_recovery'] = dict(recovery.AUTOMATIC_POLICY)
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            json.dumps(config).encode()).as_dict()
        return original(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize)
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, *recovery.CODECS))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'model_recovery': recovery.validate_transition})


def interrupt_headers(monkeypatch, transport, *, restart):
    original = transport.obtain
    state = {}
    def obtain(identifier):
        call = transport.journal.latest(identifier)
        if not state and call['phase'] == 'prepared':
            transport.journal.dispatch(call['call_id'])
            state.update(call_id=call['call_id'], request_ref=call['request_ref'])
            recovery.record_interruption(transport.journal.store, dict(
                call_id=call['call_id'], request_ref=call['request_ref'], status='interrupted',
                model_request_write_started=True, phase='response_headers', http_status=None,
                errors=[dict(type='TimeoutError', errno=None)], partial_response_base64='',
                received_bytes=0, received_sha256=hashlib.sha256(b'').hexdigest()), clock=lambda:0)
            if restart:
                raise KeyboardInterrupt('process stopped after response-header timeout')
            raise LLMError('injected response-header timeout') from TimeoutError('headers unavailable')
        return original(call['call_id'])
    monkeypatch.setattr(transport, 'obtain', obtain)
    return state


def reviews(store):
    return [row for row in read_skill_executions(store.view())
            if row['skill_invocation']['capability_id'] == 'literature.atom.review']


def assert_replacement(store, interrupted):
    old = store.view().get('model_calls', interrupted['call_id'])
    assert old['phase'] == 'dispatched' and old['usage'] is None
    replacements = [store.read_object(ref) for _, ref in store.view().references('model_calls')
                    if store.read_object(ref).get('retry')]
    assert len(replacements) == 1
    new = replacements[0]
    assert new['retry']['index'] == 1 and new['phase'] == 'committed'
    assert new['request_ref'] == old['request_ref'] == interrupted['request_ref']
    assert not store.view().references('subject_calls')
    assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('restart', [False, True])
def test_list_recovery_keeps_completed_partition_and_original_capsule(tmp_path, monkeypatch, restart):
    automatic(monkeypatch)
    path = tmp_path/'run'
    with create(path) as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, _ = attach(store, loop, context, repeat(accepted))
        truncate_first(transport, monkeypatch)
        policy.transport.choose_action = choose_batch
        try:
            loop.execute_pending(created_at=f.NOW)
            _, ref, plan = pending_plans(store.view())[0]
            for _ in range(6):
                loop.step(created_at=f.NOW, policy_model=policy)
                if frontier(store.view(), ref, plan)[1]: break
            pending, completed = frontier(store.view(), ref, plan)
            assert pending and len(completed) == 1
            before = store.view().get('model_calls', completed[0]['call_id'])
            interrupted = interrupt_headers(monkeypatch, transport, restart=restart)
            if restart:
                with pytest.raises(KeyboardInterrupt):
                    loop.step(created_at=f.NOW, policy_model=policy)
            else:
                loop.step(created_at=f.NOW, policy_model=policy)
                for _ in range(8):
                    if reviews(store): break
                    outcome = loop.step(created_at=f.NOW, policy_model=policy)
                    assert outcome['status'] == 'running', outcome
                assert len(reviews(store)) == 1
                assert transport.sends == 3
                assert_replacement(store, interrupted)
        finally:
            context.close()
    if restart:
        with create(path, reopen=True) as store:
            loop, policy, *_ = f.setup(store)
            context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
            loop.research_context = context
            policy.context_factory = context
            policy.transport.choose_action = choose_batch
            transport, _ = attach(store, loop, context, repeat(accepted))
            original = transport.obtain
            monkeypatch.setattr(transport, 'obtain', lambda call_id: original(transport.journal.latest(call_id)['call_id']))
            try:
                loop.resume(created_at=f.NOW)
                for _ in range(8):
                    if reviews(store): break
                    outcome = loop.step(created_at=f.NOW, policy_model=policy)
                    assert outcome['status'] == 'running', outcome
                assert len(reviews(store)) == 1 and transport.sends == 1
                assert_replacement(store, interrupted)
            finally:
                context.close()
    with create(path, reopen=True) as store:
        current = store.view().get('model_calls', completed[0]['call_id'])
        assert current['response_ref'] == before['response_ref'] and current['usage'] == before['usage']
        assert len(reviews(store)) == 1 and reviews(store)[0]['skill_result']['usage']['model_calls'] == 2
        totals = model_budget_usage(store.view())['scientific_reviewer']
        assert totals['unknown_usage_calls'] == 1

@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('target', ['summary', 'coverage'])
def test_summary_recovery_keeps_saved_partition_and_pending_coverage(tmp_path, monkeypatch, restart, target):
    from test_agent_context_management import _summary_fixture
    from test_agent_output_feedback import SCOPE
    from edara.agent.context_management import summaries, pieces
    from edara.agent.turn_state import pending_turn
    automatic(monkeypatch)
    path = tmp_path/'run'
    summary_payload = json.dumps({'spans': [[0, 32]]})

    def configure(store, *, initialize):
        loop, policy, transport = _summary_fixture(store, initialize=initialize)
        transport.responses = repeat(summary_payload)
        from edara.agent.research_context import validate_native_context_transition
        assert validate_native_context_transition in store._validators.values()
        loop.research_context = loop.model_ports[0].context_factory
        policy.context_factory = loop.research_context
        policy.transport.choose_action = lambda view, default: next(
            (action for action in view['legal_actions'] if action['capability_id'] == 'context.continue'), default)
        # The generic fixture transport omits NativeCallTransport's latest-call
        # resolution. Delegate this behavior without mocking the actual loop.
        for model in loop.model_ports:
            current = model.transport
            original = current.obtain
            monkeypatch.setattr(current, 'obtain',
                lambda identifier, current=current, original=original:
                original(current.journal.latest(identifier)['call_id']))
        return loop, policy, transport

    def complete(store, loop, policy, transport):
        for _ in range(20):
            if not pending_plans(store.view()): break
            outcome = loop.step(created_at=f.NOW, policy_model=policy)
            assert outcome['status'] == 'running', outcome
        assert not pending_plans(store.view())
        transport.responses = iter([json.dumps(SCOPE)])
        loop.step(created_at=f.NOW, policy_model=policy)
        executions = read_skill_executions(store.view())
        assert len(executions) == 1
        assert executions[0]['skill_invocation']['invocation_id'] == invocation
        assert_replacement(store, interrupted)
        rows = summaries(store.view(), ref)
        assert len(rows) == count
        assert rows[0] == first
        current = store.view().get('model_calls', first['call_id'])
        assert current['response_ref'] == first_call['response_ref']
        assert current['usage'] == first_call['usage']
        if target == 'coverage':
            saved_summary_committed(store)
        assert not pending_turn(store.view())

    def saved_summary_committed(store):
        current = store.view().get('model_calls', saved_summary['call_id'])
        assert current['phase'] == 'committed'
        assert current['request_ref'] == saved_summary['request_ref']
        assert current['response_ref'] == saved_summary['response_ref']
        assert current['usage'] == saved_summary['usage']
        return current

    with create(path) as store:
        loop, policy, transport = configure(store, initialize=True)
        try:
            loop.step(created_at=f.NOW, policy_model=policy)
            _, ref, plan = pending_plans(store.view())[0]
            invocation = store.read_object(ObjectRef.parse(plan['prepared_ref']))['invocation']['invocation_id']
            count = len(pieces(plan))
            assert count > 1
            loop.step(created_at=f.NOW, policy_model=policy)
            first = summaries(store.view(), ref)[0]
            first_call = store.view().get('model_calls', first['call_id'])
            failing = transport if target == 'summary' else loop.model_ports[1].transport
            interrupted = interrupt_headers(monkeypatch, failing, restart=restart)
            if restart:
                with pytest.raises(KeyboardInterrupt):
                    loop.step(created_at=f.NOW, policy_model=policy)
            else:
                outcome = loop.step(created_at=f.NOW, policy_model=policy)
                assert outcome['status'] == 'running', outcome
            if target == 'coverage':
                saved_summary = transport.journal.find_operation(f'context:{ref.sha256}:1:0')
                assert saved_summary['phase'] == 'received'
            if not restart:
                complete(store, loop, policy, transport)
                # Every partition and final science call is sent once; only
                # the injected dispatch lacks an answer and gets a replacement.
                assert transport.sends == count + 1
                assert loop.model_ports[1].transport.sends == count
        finally:
            loop.model_ports[0].context_factory.close()
    if restart:
        with create(path, reopen=True) as store:
            loop, policy, transport = configure(store, initialize=False)
            try:
                loop.resume(created_at=f.NOW)
                complete(store, loop, policy, transport)
                assert transport.sends == count - (target == 'coverage')
                assert loop.model_ports[1].transport.sends == count - 1
            finally:
                loop.model_ports[0].context_factory.close()


