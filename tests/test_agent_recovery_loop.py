"""Exercise automatic transfer recovery through actual pending Policy and Skill turns."""
import base64
import hashlib
import json

import pytest
import api_research_fixture as flow
import control_fixture
import native_proposal_fixture as native

from edara.agent import model_recovery as recovery
from edara.agent.contracts import canonical_json_bytes
from edara.agent.research_memory import context_query
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.errors import LLMError


def _automatic(monkeypatch):
    original = flow.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['model_call_recovery'] = dict(recovery.AUTOMATIC_POLICY)
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        return original(store, root)
    monkeypatch.setattr(flow, 'initialize_task', initialize)


@pytest.mark.parametrize('restart', [False, True])
def test_native_loop_recovers_captured_policy_proposer_and_reviewer(tmp_path, monkeypatch, restart):
    _automatic(monkeypatch)
    interrupted = set()
    targets = {'policy', 'compose_hypothesis', 'review_design'}
    crashed = False

    def wrap(original):
        def obtain(self, identifier):
            nonlocal crashed
            call = self.journal.latest(identifier)
            request = self.journal.store.read_object(ObjectRef.parse(call['request_ref']))
            label = ('policy' if request['operation_id'].startswith('policy:') else
                     json.loads(context_query(request).split('\n<output_correction>', 1)[0])['operation'])
            if call['phase'] == 'prepared' and not call.get('retry') and label in targets and label not in interrupted:
                interrupted.add(label)
                self.journal.dispatch(call['call_id'])
                if restart and label == 'policy' and not crashed:
                    crashed = True
                    raise KeyboardInterrupt('process ended after dispatch without a transfer diagnostic')
                recovery.record_interruption(self.journal.store, dict(
                    call_id=call['call_id'], request_ref=call['request_ref'], status='interrupted',
                    model_request_write_started=True, phase='body', http_status=200,
                    errors=[{'type': 'ConnectionResetError', 'errno': 10054}],
                    partial_response_base64=base64.b64encode(b'partial').decode(),
                    received_bytes=7, received_sha256=hashlib.sha256(b'partial').hexdigest()), clock=lambda: 0)
                raise LLMError('injected interrupted transfer') from ConnectionResetError('network changed')
            return original(self, call['call_id'])
        return obtain

    monkeypatch.setattr(native.ProposalTransport, 'obtain', wrap(native.ProposalTransport.obtain))
    monkeypatch.setattr(control_fixture.PolicyTransport, 'obtain', wrap(control_fixture.PolicyTransport.obtain))
    path = tmp_path / 'run'
    with flow.open_store(path) as store:
        loop, policy, subject, _ = flow.setup(store, tmp_path / 'unused', target='proposal-prefix')
        codecs, validators = tuple(store._codecs.values()), dict(store._validators)
        try:
            if restart:
                with pytest.raises(KeyboardInterrupt):
                    loop.run(clock=lambda: flow.NOW, policy_model=policy)
                assert any(call['phase'] == 'dispatched' for _, call in recovery.active_calls(store.view()))
            else:
                result = loop.run(clock=lambda: flow.NOW, policy_model=policy)
                assert result['status'] == 'completed', result
                assert not subject.calls
                assert store.verify()['verdict'] == 'passed'
        finally:
            loop.research_context.close()
    if restart:
        with AgentStateStoreV2.open(path, codecs=codecs, validators=validators, writable=True) as store:
            loop, policy, subject, _ = flow.setup(store, tmp_path / 'unused',
                                                target='proposal-prefix', initialize=False)
            try:
                loop.resume(created_at=flow.NOW)
                result = loop.run(clock=lambda: flow.NOW, policy_model=policy)
                assert result['status'] == 'completed', result
                assert not subject.calls
                assert store.verify()['verdict'] == 'passed'
            finally:
                loop.research_context.close()
    assert interrupted == targets
    with AgentStateStoreV2.open(path, codecs=codecs, validators=validators) as store:
        rows = [store.read_object(ref) for _, ref in store.view().references('model_calls')]
        replaced = [row for row in rows if row.get('retry')]
        assert len(replaced) == 3
        assert all(row['phase'] == 'committed' and row['retry']['index'] == 1 for row in replaced)
        for row in replaced:
            previous = store.read_object(ObjectRef.parse(row['retry']['previous_ref']))
            assert previous['phase'] == 'dispatched'
            assert row['request_ref'] == previous['request_ref']
        assert not store.view().references('subject_calls')



def test_uncertain_call_does_not_hide_an_unrelated_storage_failure(monkeypatch):
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent.store_v2 import StateStoreError
    loop = object.__new__(NativeResearchLoop)
    def broken(**kwargs):
        raise StateStoreError('injected disk integrity failure')
    monkeypatch.setattr(loop, '_step', broken)
    monkeypatch.setattr(loop, '_uncertain_delivery', lambda: 'model_response_uncertain')
    with pytest.raises(StateStoreError, match='disk integrity'):
        loop.step(created_at=flow.NOW)
