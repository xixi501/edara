"""One explicit delivery-mode change, using real journal/HTTP boundaries offline."""
import base64
import json
from copy import deepcopy
import pytest
import test_work_continuation as w
from edara.agent import work_continuation as work, model_recovery as recovery
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.run_control import control_batch
from edara.agent.call_journal import CallOutcomeUnknown
from edara.errors import LLMError
from edara.llm.client import LLMClient


def exhausted(tmp_path, monkeypatch, failure='headers'):
    store, ledger, call, now = w.setup(tmp_path, monkeypatch)
    w.m.c.sockets(monkeypatch, failure)
    current = call
    for _ in range(2):
        current = w.m.interrupt_and_replace(store, ledger, current, now)
    with pytest.raises(LLMError):
        w.m.c.transport(store, ledger).obtain(current)
    store.commit(store.head(), control_batch(store, status='paused', reason_code='user_paused', created_at=w.m.c.NOW))
    return store, ledger, call, current


def grant(store, current):
    return work.extend_recovery(store, current, expected_state_ref=store.head().as_dict(),
        reason='Explicit delivery strategy after repeated header timeouts', created_at=w.m.c.NOW, stream=True)


def stream_bytes(done=True):
    events = [dict(model=w.m.c.model.MODEL, choices=[dict(index=0, delta=dict(content='{"answer":'), finish_reason=None)]),
        dict(model=w.m.c.model.MODEL, choices=[dict(index=0, delta=dict(content='"fixture"}'), finish_reason='stop')],
             usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7))]
    return ('\n\n'.join('data: '+json.dumps(x) for x in events) + ('\n\ndata: [DONE]\n' if done else '\n')).encode()


def test_stream_replacement_preserves_history_and_replays_original_operation(tmp_path, monkeypatch):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    try:
        before = dict(store.view().references('model_calls')); billed = deepcopy(ledger.receipt()['attempts'])
        row = grant(store, current)
        assert row['replacement_index'] == 3 and ledger.receipt()['attempts'] == billed
        assert recovery.latest_call(store.view(), original)['call_id'] == current
        store = w.reopen(store, tmp_path)
        replacement = recovery.recover_unknown_dispatch(store, current, reason='Use authorized stream replacement')
        fresh = store.view().get('model_calls', replacement)
        prior = store.view().get('model_calls', current)
        assert fresh['request_ref'] != prior['request_ref'] and fresh['retry']['index'] == 3
        for key, ref in before.items():
            assert store.view().reference('model_calls', key) == ref
        assert recovery.latest_call(store.view(), original) == fresh
        assert recovery.latest_call(store.view(), current) == fresh
        req = store.read_object(ObjectRef.parse(fresh['request_ref']))
        old_req = store.read_object(ObjectRef.parse(prior['request_ref']))
        expected = deepcopy(old_req); expected['parameters']['request_options']['stream'] = True
        assert req == expected
        assert work.recovery_delay(store.view(), fresh, 4) is None
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=w.m.c.NOW))
        raw = stream_bytes()
        monkeypatch.setattr(w.m.c.model, 'response_bytes', lambda: raw)
        sockets = w.m.c.sockets(monkeypatch, 'none')
        runner = w.m.c.transport(store, ledger)
        assert runner.client.request_options == {}
        result = runner.obtain(original)
        assert json.loads(result[0]) == {'answer': 'fixture'}
        assert runner.client.request_options == {} and sockets['connects'] == 1
        body = next(x for x in sockets['writes'] if x.startswith(b'{'))
        assert json.loads(body)['stream'] is True
        assert ledger.receipt()['attempts'][:-1] == billed
        assert ledger.receipt()['attempts'][-1]['status'] == 'completed'
        with pytest.raises(CallOutcomeUnknown): runner.journal.saved_response(original)
        saved, _ = runner.journal.saved_response(replacement)
        assert base64.b64decode(json.loads(saved)['provider_transport_base64']) == raw
        store = w.reopen(store, tmp_path)
        assert w.m.c.transport(store, ledger).obtain(current) == result
        assert sockets['connects'] == 1 and store.verify()['verdict'] == 'passed'
    finally:
        LLMClient.clear_budget(); store.close()


@pytest.mark.parametrize('field', ['messages', 'model', 'max_tokens', 'temperature', 'request_options'])
def test_stream_grant_rejects_unrelated_request_change(tmp_path, monkeypatch, field):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    try:
        before = store.head()
        commit = work._commit
        def corrupt(s, collection, schema, facts, evidence, reason, created_at):
            request = s.read_object(ObjectRef.parse(facts['replacement_request_ref']))
            if field == 'messages': request['messages'][1]['content'] += 'different science'
            elif field == 'model': request['model_identity']['model_id'] = 'different-model'
            elif field == 'request_options': request['parameters']['request_options']['reasoning_effort'] = 'low'
            else: request['parameters'][field] += 1
            facts = dict(facts, replacement_request_ref=s.put_object('model_request', request).as_dict())
            return commit(s, collection, schema, facts, evidence, reason, created_at)
        monkeypatch.setattr(work, '_commit', corrupt)
        with pytest.raises(StateStoreError, match='changed the scientific request'):
            grant(store, current)
        assert store.head() == before and not store.view().references(work.RECOVERY)
    finally:
        LLMClient.clear_budget(); store.close()


def test_stream_requires_captured_header_timeout(tmp_path, monkeypatch):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch, failure='body')
    try:
        before = store.head()
        with pytest.raises(StateStoreError, match='header timeout'): grant(store, current)
        assert store.head() == before
    finally:
        LLMClient.clear_budget(); store.close()


def test_stream_rejects_stale_state_and_predecessor_identity(tmp_path, monkeypatch):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    try:
        with pytest.raises(StateStoreError, match='exact latest call'): grant(store, original)
        expected = store.head().as_dict(); grant(store, current)
        with pytest.raises(StateStoreError, match='exact paused'):
            work.extend_recovery(store, current, expected_state_ref=expected, reason='stale', created_at=w.m.c.NOW, stream=True)
    finally:
        LLMClient.clear_budget(); store.close()


def test_stream_does_not_allow_client_option_drift(tmp_path, monkeypatch):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    try:
        grant(store, current)
        replacement = recovery.recover_unknown_dispatch(store, current, reason='explicit replacement')
        request = store.read_object(ObjectRef.parse(store.view().get('model_calls', replacement)['request_ref']))
        runner = w.m.c.transport(store, ledger)
        runner.client.request_options = {'reasoning_effort': 'low'}
        with pytest.raises(StateStoreError, match='request options drifted'): runner._validate_client(request)
        assert store.view().get('model_calls', replacement)['phase'] == 'prepared'
    finally:
        LLMClient.clear_budget(); store.close()


def test_incomplete_stream_is_retained_without_scientific_success(tmp_path, monkeypatch):
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    try:
        grant(store, current)
        replacement = recovery.recover_unknown_dispatch(store, current, reason='explicit replacement')
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=w.m.c.NOW))
        monkeypatch.setattr(w.m.c.model, 'response_bytes', lambda: stream_bytes(False))
        sockets = w.m.c.sockets(monkeypatch, 'none')
        with pytest.raises((LLMError, StateStoreError)):
            w.m.c.transport(store, ledger).obtain(original)
        row = store.view().get('model_calls', replacement)
        assert row['phase'] != 'committed' and not row['science_updates'] and sockets['connects'] == 1
        assert ledger.receipt()['attempts'][-1]['status'] != 'completed'
        assert not store.view().references('subject_calls')
    finally:
        LLMClient.clear_budget(); store.close()


def deadline_exhausted(tmp_path, monkeypatch):
    import http.client
    from edara.llm import transfer_diagnostics as td
    store, ledger, original, current = exhausted(tmp_path, monkeypatch)
    grant(store, current)
    current = recovery.recover_unknown_dispatch(store, current, reason='stream delivery')
    store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=w.m.c.NOW))
    with monkeypatch.context() as patch:
        patch.setattr(w.m.c.model, 'response_bytes', lambda: stream_bytes(False))
        w.m.c.sockets(patch, 'none')
        clock = [100.0]
        patch.setattr(td.time, 'monotonic', lambda: clock[0])
        read = http.client.HTTPResponse.read1
        def late_read(self, amount):
            value = read(self, amount)
            clock[0] += 2
            return value
        patch.setattr(http.client.HTTPResponse, 'read1', late_read)
        runner = w.m.c.transport(store, ledger); runner.client.timeout = 1
        with pytest.raises(LLMError): runner.obtain(current)
    store.commit(store.head(), control_batch(store, status='paused', reason_code='user_paused', created_at=w.m.c.NOW))
    return store, ledger, original, current


@pytest.mark.parametrize('failure', [False, True])
def test_deadline_grant_bound_replacement_and_client_restore(tmp_path, monkeypatch, failure):
    store, ledger, original, current = deadline_exhausted(tmp_path, monkeypatch)
    try:
        refs = dict(store.view().references('model_calls')); charges = deepcopy(ledger.receipt()['attempts'])
        state = store.head().as_dict()
        row = work.extend_recovery(store, current, expected_state_ref=state,
            reason='Measured streaming total timeout', created_at=w.m.c.NOW, double_response_timeout=True)
        assert row['replacement_index'] == 4 and row['response_timeout_seconds'] == 2
        with pytest.raises(StateStoreError, match='exact paused'):
            work.extend_recovery(store, current, expected_state_ref=state,
                reason='stale', created_at=w.m.c.NOW, double_response_timeout=True)
        store = w.reopen(store, tmp_path)
        replacement = recovery.recover_unknown_dispatch(store, current, reason='authorized longer deadline')
        fresh = store.view().get('model_calls', replacement)
        assert fresh['request_ref'] == store.view().get('model_calls', current)['request_ref']
        for key, ref in refs.items(): assert store.view().reference('model_calls', key) == ref
        assert work.response_timeout(store.view(), fresh, 1) == 2
        assert work.response_timeout(store.view(), store.view().get('model_calls', current), 1) == 1
        assert work.response_timeout(store.view(), dict(fresh, retry=dict(fresh['retry'], index=5)), 1) == 1
        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=w.m.c.NOW))
        runner = w.m.c.transport(store, ledger); runner.client.timeout = 1
        chat = runner.client.chat; seen = []
        def observed(*args, **kwargs):
            seen.append(runner.client.timeout)
            return chat(*args, **kwargs)
        monkeypatch.setattr(runner.client, 'chat', observed)
        monkeypatch.setattr(w.m.c.model, 'response_bytes', lambda: stream_bytes())
        w.m.c.sockets(monkeypatch, 'body' if failure else 'none')
        if failure:
            with pytest.raises(LLMError): runner.obtain(original)
        else:
            assert json.loads(runner.obtain(original)[0]) == {'answer': 'fixture'}
        assert seen == [2] and runner.client.timeout == 1
        assert ledger.receipt()['attempts'][:-1] == charges
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'
    finally:
        LLMClient.clear_budget(); store.close()


@pytest.mark.parametrize('change', [dict(http_status=503), dict(received_bytes=0),
    dict(elapsed_seconds=0), dict(timeout_seconds=1801), dict(errors=[dict(type='IncompleteRead')])])
def test_deadline_grant_rejects_ineligible_transport(tmp_path, monkeypatch, change):
    store, ledger, original, current = deadline_exhausted(tmp_path, monkeypatch)
    try:
        old = store.view().get('model_calls', current)
        diagnostic, _, _ = recovery._diagnostic(store, old, reason='check', clock=lambda: 0)
        with pytest.raises(StateStoreError, match='streaming total-deadline'):
            work.extended_response_timeout(store.view(), old, dict(diagnostic, **change))
        with pytest.raises(StateStoreError, match='exact latest call'):
            work.extend_recovery(store, original, expected_state_ref=store.head().as_dict(),
                reason='wrong identity', created_at=w.m.c.NOW, double_response_timeout=True)
    finally:
        LLMClient.clear_budget(); store.close()


def test_deadline_grant_rejects_tampering(tmp_path, monkeypatch):
    store, ledger, original, current = deadline_exhausted(tmp_path, monkeypatch)
    try:
        head = store.head(); commit = work._commit
        def corrupt(s, collection, schema, facts, evidence, reason, created_at):
            return commit(s, collection, schema, dict(facts, response_timeout_seconds=3), evidence, reason, created_at)
        monkeypatch.setattr(work, '_commit', corrupt)
        with pytest.raises(StateStoreError, match='differs from its captured timeout'):
            work.extend_recovery(store, current, expected_state_ref=head.as_dict(),
                reason='tamper', created_at=w.m.c.NOW, double_response_timeout=True)
        assert store.head() == head
    finally:
        LLMClient.clear_budget(); store.close()
