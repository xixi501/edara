import json
import signal

import pytest

from edara.agent.cooperative_pause import (PauseRequested, check_pause,
                                           interrupt_scope, request_pause)
from edara.agent.store_v2 import StateStoreError


def test_pause_waits_for_response_boundary_and_acknowledges_once(tmp_path, monkeypatch):
    import test_agent_model_transport as transport
    from edara.llm.client import LLMClient
    ledger = transport.LLMBudgetLedger(transport._policy(), tmp_path/'billing.json')
    requests = []
    try:
        with transport.create(tmp_path) as store:
            call, _ = transport.prepare(store)
            class Response:
                def __enter__(self): return self
                def __exit__(self, *_): return False
                def read(self):
                    request_pause(tmp_path, run_id=store.run_id, reason='Pause during provider response')
                    return transport.response_bytes()
            def urlopen(request, timeout):
                requests.append(request)
                return Response()
            monkeypatch.setattr('urllib.request.urlopen', urlopen)
            with interrupt_scope(tmp_path, run_id=store.run_id) as stop:
                received = transport.transport(store, ledger).obtain(call)
                assert store.view().get('model_calls', call)['phase'] == 'received'
                with pytest.raises(PauseRequested):
                    check_pause()
                assert stop()
        with transport.reopen(tmp_path) as store:
            with interrupt_scope(tmp_path, run_id=store.run_id) as stop:
                assert not stop()
                assert transport.transport(store, ledger).obtain(call) == received
                assert len(requests) == len(ledger.receipt()['attempts']) == 1
                assert store.verify()['verdict'] == 'passed'
    finally:
        LLMClient.clear_budget()


def test_new_pause_during_acknowledgement_survives(tmp_path):
    with interrupt_scope(tmp_path, run_id='run-a') as stop:
        first = request_pause(tmp_path, run_id='run-a', reason='first')
        assert stop()
        second = request_pause(tmp_path, run_id='run-a', reason='second')
    acknowledged = json.loads((tmp_path/'control/pause-acknowledged.json').read_bytes())
    assert acknowledged['request_id'] == first['request_id']
    with interrupt_scope(tmp_path, run_id='run-a') as stop:
        assert stop()
    assert json.loads((tmp_path/'control/pause-acknowledged.json').read_bytes())['request_id'] == second['request_id']


def test_pause_for_wrong_run_and_second_interrupt(tmp_path):
    request_pause(tmp_path, run_id='wrong', reason='wrong target')
    with interrupt_scope(tmp_path, run_id='right'):
        with pytest.raises(StateStoreError, match='invalid'):
            check_pause()
    with interrupt_scope() as stop:
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        assert stop()
        with pytest.raises(KeyboardInterrupt):
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
