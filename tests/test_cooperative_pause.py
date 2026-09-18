import signal

import pytest

from edara.agent.cooperative_pause import PauseRequested, check_pause, interrupt_scope


def test_first_interrupt_defers_second_interrupt_forces_and_restores_handler():
    previous = signal.getsignal(signal.SIGINT)
    with interrupt_scope() as requested:
        check_pause()
        handler = signal.getsignal(signal.SIGINT)
        handler(signal.SIGINT, None)
        assert requested()
        with pytest.raises(PauseRequested):
            check_pause()
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGINT, None)
    assert signal.getsignal(signal.SIGINT) == previous
    check_pause()


def test_interrupt_saves_inflight_response_and_prevents_next_send(tmp_path):
    from test_agent_call_journal import create, capsule
    from edara.agent.call_journal import ModelCallJournal
    with create(tmp_path) as store:
        journal = ModelCallJournal(store)
        first = journal.prepare('first', capsule(store), parameters={'max_tokens': 20})
        with interrupt_scope():
            journal.dispatch(first)
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            journal.save_response(first, b'provider-response',
                                  usage={'input_tokens': 3, 'output_tokens': 2, 'total_tokens': 5})
            second = journal.prepare('second', capsule(store), parameters={'max_tokens': 20})
            with pytest.raises(PauseRequested):
                journal.dispatch(second)
        assert journal.record(first)['phase'] == 'received'
        assert journal.record(second)['phase'] == 'prepared'
        assert journal.saved_response(first)[0] == b'provider-response'
        store.verify()
