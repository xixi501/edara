"""Actual HTTP/journal boundaries; communication failure is not a verdict."""
import json
import subprocess
import sys
import pytest
import test_agent_connection_recovery as c
from edara.agent import connection_recovery as unsent, model_recovery as recovery
from edara.agent.call_journal import CallOutcomeUnknown, ModelCallJournal
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate, StateStoreError
from edara.agent.run_control import CONFIG_SCHEMA, control_batch
from edara.agent.model_budget_state import model_budget_usage, ModelBudgetExceeded
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient
from edara.errors import LLMError


@pytest.fixture(autouse=True)
def budget_scope():
    LLMClient.clear_budget()
    yield
    LLMClient.clear_budget()


def setup(path, monkeypatch, *, extra_config=None, enable_recovery=True, call_limit=8):
    codecs = (*c.CODECS, unsent.CODEC, *recovery.CODECS)
    validators = c.VALIDATORS | {'connection_recovery': unsent.validate_recovery_transition,
                                'model_recovery': recovery.validate_transition}
    monkeypatch.setattr(c, 'CODECS', codecs)
    monkeypatch.setattr(c, 'VALIDATORS', validators)
    config = dict(control=dict(schema_version=CONFIG_SCHEMA, target='evidence-prefix',
        limits=dict(max_steps=96, max_executor_calls=88, max_network_requests=120, max_download_bytes=10000)),
        model_call_recovery=recovery.DEFAULT_POLICY, billing_policy=c.model._policy())
    config.update(extra_config or {})
    if not enable_recovery:
        config.pop('model_call_recovery')
    original = c.model.create
    monkeypatch.setattr(c.model, 'create', lambda path: original(path, config=config))
    original_payload = c.model.payload
    def payload(store, **kwargs):
        root = original_payload(store, **kwargs)
        root['hard_budget'].update(max_model_calls=call_limit, max_input_tokens=20000, max_output_tokens=1000)
        from edara.agent.store_v2 import ObjectRef
        from edara.agent.task_state import CAPSULE_SCHEMA
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        for role in authorization['roles'].values():
            role.update(max_calls=call_limit, max_input_tokens=20000, max_output_tokens=1000)
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, json.dumps(authorization).encode()).as_dict()
        return root
    monkeypatch.setattr(c.model, 'payload', payload)
    store = c.create(path, monkeypatch, limit=120)
    ledger = LLMBudgetLedger(c.model._policy(), path/'billing.json')
    call, context = c.model.prepare(store)
    now = [1000.0]
    original_record, original_wait = recovery.record_interruption, recovery.wait_for_call
    monkeypatch.setattr(recovery, 'record_interruption', lambda s,v: original_record(s,v,clock=lambda:now[0]))
    monkeypatch.setattr(recovery, 'wait_for_call', lambda call: original_wait(call,clock=lambda:now[0],
        sleep=lambda n:now.__setitem__(0,now[0]+n)))
    return store, ledger, call, now


def interrupt_and_replace(store, ledger, call, now):
    with pytest.raises(LLMError):
        c.transport(store, ledger).obtain(call)
    assert recovery.latest_call(store.view(), call)['phase'] == 'dispatched'
    before = len(ledger.receipt()['attempts'])
    with pytest.raises(CallOutcomeUnknown):
        c.transport(store, ledger).obtain(call)
    assert len(ledger.receipt()['attempts']) == before
    return recovery.recover_unknown_dispatch(store, call,
        reason='fixture explicitly authorizes one replacement',
        expected_state_sha256=store.head().sha256, clock=lambda: now[0], created_at=c.NOW)


def test_campaign_replacement_reservation_survives_interruption_before_send(tmp_path, monkeypatch):
    from test_agent_campaign_budget import campaign
    from edara.agent.campaign_budget import CampaignLedger, campaign_policy
    binding = dict(campaign(tmp_path/'campaign'), bucket='research')
    pricing = campaign_policy(json.loads((tmp_path/'campaign/campaign.json').read_bytes()), 'research')
    monkeypatch.setattr(c.model, '_policy', lambda:pricing)
    monkeypatch.setattr(c.model, 'MODEL', 'deepseek-v4-flash')
    monkeypatch.setattr(c.model, 'BASE_URL', 'https://api.deepseek.com')
    monkeypatch.setattr(c.model, 'IDENTITY', dict(adapter_id='offline-official',model_id='deepseek-v4-flash',provider_endpoint_id='deepseek-official'))
    original_response = c.model.response_bytes
    monkeypatch.setattr(c.model, 'response_bytes', lambda:original_response(model='deepseek-v4-flash'))
    store, _, call, now = setup(tmp_path/'run', monkeypatch, extra_config={'campaign':binding})
    state = c.sockets(monkeypatch, 'body_once')
    original = ModelCallJournal.dispatch
    def interrupt(self, key):
        if key != call: raise KeyboardInterrupt()
        return original(self,key)
    monkeypatch.setattr(ModelCallJournal, 'dispatch', interrupt)
    run_id = store.run_id
    with store, CampaignLedger(binding, scope_id=run_id) as ledger:
        interrupt_and_replace(store, ledger, call, now)
        with pytest.raises(KeyboardInterrupt): c.transport(store,ledger).obtain(call)
        before = ledger.receipt()
        assert len(before['attempts']) == 2
        assert recovery.latest_call(store.view(),call)['phase'] == 'prepared'
    monkeypatch.setattr(ModelCallJournal, 'dispatch', original)
    with AgentStateStoreV2.open(tmp_path/'run',codecs=c.CODECS,validators=c.VALIDATORS,writable=True) as store:
        with CampaignLedger(binding,scope_id=run_id) as ledger:
            assert json.loads(c.transport(store,ledger).obtain(call)[0]) == {'answer':'fixture'}
            after = ledger.receipt()
            assert len(after['attempts']) == 2 and after['attempts'][0] == before['attempts'][0]
            assert after['attempts'][1]['status'] == 'completed'
            assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('failure', ['body_once', 'headers_once'])
def test_ended_transfer_replaced_with_same_input_separate_charge_and_reused_result(tmp_path, monkeypatch, failure):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    state = c.sockets(monkeypatch, failure)
    with store:
        transport = c.transport(store, ledger)
        interrupt_and_replace(store, ledger, call, now)
        value = transport.obtain(call)
        replacement = transport.last_call_id
        assert replacement != call and state['connects'] == 2 and now[0] == 1005
        old, new = ModelCallJournal(store).record(call), ModelCallJournal(store).record(replacement)
        assert old['phase'] == 'dispatched' and old['usage'] is None
        assert new['phase'] == 'received' and new['request_ref'] == old['request_ref']
        receipt = ledger.receipt()
        assert len(receipt['attempts']) == 2
        assert receipt['attempts'][0]['status'] == 'billing_uncertain'
        assert receipt['attempts'][1]['status'] == 'completed'
        assert model_budget_usage(store.view())['proposer']['calls'] == 2
        assert model_budget_usage(store.view())['proposer']['unknown_usage_calls'] == 1
        assert c.transport(store, ledger).obtain(call) == value and state['connects'] == 2
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=c.CODECS, validators=c.VALIDATORS, writable=True) as store:
        ledger = LLMBudgetLedger(c.model._policy(), tmp_path/'billing.json')
        assert c.transport(store, ledger).obtain(call) == value and state['connects'] == 2
        assert len(ledger.receipt()['attempts']) == 2
    if failure == 'body_once':
        code = '''
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[3])
import test_agent_connection_recovery as c
from edara.agent import connection_recovery as u, model_recovery as r
from edara.agent.store_v2 import AgentStateStoreV2
from edara.llm.budget import LLMBudgetLedger
from edara.llm.client import LLMClient
def forbidden(*a,**k): raise AssertionError('Saved replacement must not send HTTP.')
LLMClient._open_live=forbidden
with AgentStateStoreV2.open(Path(sys.argv[1]),codecs=(*c.CODECS,u.CODEC,*r.CODECS),
    validators=c.VALIDATORS|{'connection_recovery':u.validate_recovery_transition,'model_recovery':r.validate_transition},writable=True) as store:
 ledger=LLMBudgetLedger(c.model._policy(),Path(sys.argv[1])/'billing.json')
 assert json.loads(c.transport(store,ledger).obtain(sys.argv[2])[0])=={'answer':'fixture'}
 assert len(ledger.receipt()['attempts'])==2
 assert store.verify()['verdict']=='passed'
print('replacement reused in new process')
'''
        from pathlib import Path
        checked = subprocess.run([sys.executable,'-c',code,str(tmp_path),call,str(Path(__file__).parent)],
                                 text=True,capture_output=True,timeout=60)
        assert checked.returncode == 0, checked.stderr


def test_exhaustion_survives_reopen_and_does_not_create_fourth_request(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    state = c.sockets(monkeypatch, 'body')
    with store:
        first = interrupt_and_replace(store, ledger, call, now)
        second = interrupt_and_replace(store, ledger, first, now)
        with pytest.raises(LLMError): c.transport(store, ledger).obtain(second)
        with pytest.raises(CallOutcomeUnknown):
            recovery.replacement(ModelCallJournal(store), second, reason='explicit fixture replacement')
        assert state['connects'] == 3 and now[0] == 1035
        assert len(ledger.receipt()['attempts']) == 3
        assert len(store.view().references('model_interruptions')) == 3
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=c.CODECS, validators=c.VALIDATORS, writable=True) as store:
        with pytest.raises(CallOutcomeUnknown): c.transport(store, ledger).obtain(call)
        assert state['connects'] == 3 and len(ledger.receipt()['attempts']) == 3


def test_reopen_in_backoff_keeps_request_and_deadline(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    state = c.sockets(monkeypatch, 'body_once')
    wait = recovery.wait_for_call
    def interrupt(row):
        if row.get('retry'): raise KeyboardInterrupt()
    monkeypatch.setattr(recovery, 'wait_for_call', interrupt)
    with store:
        interrupt_and_replace(store, ledger, call, now)
        with pytest.raises(KeyboardInterrupt): c.transport(store, ledger).obtain(call)
        last = recovery.latest_call(store.view(), call)
        assert last['phase'] == 'prepared' and last['retry']['not_before'] == 1005
        assert len(ledger.receipt()['attempts']) == 1
    now[0] = 1003
    monkeypatch.setattr(recovery, 'wait_for_call', wait)
    with AgentStateStoreV2.open(tmp_path, codecs=c.CODECS, validators=c.VALIDATORS, writable=True) as store:
        ledger = LLMBudgetLedger(c.model._policy(), tmp_path/'billing.json')
        assert json.loads(c.transport(store, ledger).obtain(call)[0]) == {'answer':'fixture'}
        assert now[0] == 1005 and state['connects'] == 2 and len(ledger.receipt()['attempts']) == 2


def test_unknown_process_exit_without_interruption_is_not_replaced(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    with store:
        ModelCallJournal(store).dispatch(call)
        with pytest.raises(CallOutcomeUnknown): c.transport(store, ledger).obtain(call)
        assert len(store.view().references('model_calls')) == 1 and not ledger.receipt()['attempts']


def test_explicit_unknown_dispatch_recovery_creates_one_bounded_replacement(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    state = c.sockets(monkeypatch, 'none')
    with store:
        ModelCallJournal(store).dispatch(call)
        store.commit(
            store.head(),
            control_batch(
                store,
                status='paused',
                reason_code='model_response_uncertain',
                created_at=c.NOW,
            ),
        )
        replacement = recovery.recover_unknown_dispatch(
            store,
            call,
            reason='operator authorized one replacement after process interruption',
            expected_state_sha256=store.head().sha256,
            clock=lambda: now[0],
            created_at=c.NOW,
        )
        assert replacement != call
        assert ModelCallJournal(store).record(call)['phase'] == 'dispatched'
        assert recovery.latest_call(store.view(), call)['call_id'] == replacement
        authorization = store.view().get('model_replacement_authorizations', replacement)
        assert authorization['reason'] == 'operator authorized one replacement after process interruption'
        assert authorization['replacement_call_id'] == replacement
        diagnostic = recovery.transfer(
            store.view(),
            store.view().get('model_interruptions', call),
        )
        assert diagnostic['status'] == 'unknown' and diagnostic['received_bytes'] == 0
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert recovery.recover_unknown_dispatch(
            store,
            call,
            reason='idempotent recovery check',
            clock=lambda: now[0],
            created_at=c.NOW,
        ) == replacement

        store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=c.NOW))
        value = c.transport(store, ledger).obtain(call)
        assert json.loads(value[0]) == {'answer': 'fixture'}
        assert state['connects'] == 1
        assert ModelCallJournal(store).record(replacement)['phase'] == 'received'
        assert ledger.receipt()['attempts'][0]['status'] == 'completed'
        assert c.transport(store, ledger).obtain(call) == value
        assert state['connects'] == 1
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('failure,match', [
    ('no_policy', 'does not authorize'),
    ('no_validator', 'interruption validator'),
    ('missing_call', 'captured model call'),
    ('prepared', 'unresolved dispatched call'),
    ('received', 'unresolved dispatched call'),
    ('committed', 'unresolved dispatched call'),
    ('stale_head', 'Run state changed'),
    ('ineligible', 'eligible transfer'),
    ('exhausted', 'allowance is exhausted'),
    ('call_budget', 'calls budget is exhausted'),
    ('cost_budget', 'monetary budget is exhausted'),
])
def test_recovery_preflight_rejection_preserves_state(tmp_path, monkeypatch, failure, match):
    if failure == 'cost_budget':
        original = c.model._policy
        monkeypatch.setattr(c.model, '_policy', lambda: dict(original(), max_cost_microusd=600))
    configured = ({'model_call_recovery': dict(recovery.DEFAULT_POLICY, retry_delays_seconds=[5])}
                  if failure == 'exhausted' else None)
    store, ledger, call, now = setup(tmp_path, monkeypatch,
        enable_recovery=failure != 'no_policy', call_limit=1 if failure == 'call_budget' else 8,
        extra_config=configured)
    with store:
        journal = ModelCallJournal(store)
        if failure in {'received', 'committed'}:
            c.sockets(monkeypatch, 'none')
            c.transport(store, ledger).obtain(call)
            if failure == 'committed':
                from edara.agent.store_v2 import ObjectRef
                from edara.agent.task_state import read_task_root
                ref = ObjectRef.parse(read_task_root(store.view())['initial_input_capsules'][0])
                journal.commit_science(call, [StateUpdate('fixture_results', 'saved', ref)])
        elif failure == 'exhausted':
            c.sockets(monkeypatch, 'body')
            call = interrupt_and_replace(store, ledger, call, now)
            with pytest.raises(LLMError):
                c.transport(store, ledger).obtain(call)
        elif failure != 'prepared':
            journal.dispatch(call)
        if failure == 'ineligible':
            import hashlib
            recovery.record_interruption(store, dict(call_id=call,
                request_ref=journal.record(call)['request_ref'], status='interrupted',
                model_request_write_started=True, phase='response_headers', http_status=401,
                errors=[{'type': 'HTTPError'}], received_bytes=0,
                received_sha256=hashlib.sha256(b'').hexdigest(), partial_response_base64=''))
        store.commit(store.head(), control_batch(store, status='paused',
            reason_code='model_response_uncertain', created_at=c.NOW))
        if failure == 'no_validator':
            monkeypatch.delitem(store._validators, 'model_recovery')
        before = store.head()
        control = store.view().get('run_control', 'current')
        calls = store.view().references('model_calls')
        receipt = ledger.receipt()
        def forbidden(*args, **kwargs):
            raise AssertionError('Rejected recovery must not attempt writes or model calls.')
        with monkeypatch.context() as guard:
            for method in ('put_object', 'put_blob', 'commit'):
                guard.setattr(store, method, forbidden)
            guard.setattr(LLMClient, 'chat', forbidden)
            with pytest.raises(StateStoreError, match=match):
                recovery.recover_unknown_dispatch(store,
                    'missing-call' if failure == 'missing_call' else call,
                    reason='explicit offline fixture authorization',
                    expected_state_sha256='0' * 64 if failure == 'stale_head' else before.sha256)
        assert store.head() == before
        assert store.view().get('run_control', 'current') == control
        assert store.view().references('model_calls') == calls
        assert ledger.receipt() == receipt


@pytest.mark.parametrize('replacement_phase', ['prepared', 'received'])
def test_recovery_of_existing_replacement_does_not_resume_another_pause(tmp_path, monkeypatch, replacement_phase):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    c.sockets(monkeypatch, 'none')
    with store:
        ModelCallJournal(store).dispatch(call)
        replacement = recovery.recover_unknown_dispatch(store, call,
            reason='initial explicit fixture authorization', clock=lambda: now[0], created_at=c.NOW)
        if replacement_phase == 'received':
            c.transport(store, ledger).obtain(call)
        store.commit(store.head(), control_batch(store, status='paused',
            reason_code='user_paused', created_at=c.NOW))
        before = store.head()
        control = store.view().get('run_control', 'current')
        receipt = ledger.receipt()
        def forbidden(*args, **kwargs):
            raise AssertionError('Idempotent recovery must not write or call a model.')
        with monkeypatch.context() as guard:
            for method in ('put_object', 'put_blob', 'commit'):
                guard.setattr(store, method, forbidden)
            guard.setattr(LLMClient, 'chat', forbidden)
            assert recovery.recover_unknown_dispatch(store, call,
                reason='repeat initial recovery', expected_state_sha256=before.sha256) == replacement
        assert store.head() == before
        assert store.view().get('run_control', 'current') == control
        assert ledger.receipt() == receipt


@pytest.mark.parametrize('error,status', [('SSLCertVerificationError',None), ('HTTPError',429), ('HTTPError',401), ('ValueError',200)])
def test_permanent_errors_and_provider_rejections_are_ineligible(error, status):
    assert not recovery.retryable(dict(errors=[dict(type=error)], http_status=status, phase='body'))


@pytest.mark.parametrize('sse_error', [False, True])
def test_terminal_stream_error_preserves_bytes_and_reuses_bounded_replacement(tmp_path, monkeypatch, sse_error):
    import base64
    monkeypatch.setattr(c.model, 'PARAMETERS', {**c.model.PARAMETERS, 'request_options': {'stream': True}})
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    prefix = b'data: '+json.dumps({'model': c.model.MODEL, 'choices': [
        {'delta': {'content': '{"answer":'}}]}).encode()+b'\n\n'
    failed = prefix+(b'data: ' if sse_error else b'')+b'{"error":{"code":"500","message":"operation failed"}}\n'
    event = dict(model=c.model.MODEL, choices=[dict(index=0, finish_reason='stop',
        delta=dict(content='{"answer":"fixture"}'))], usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7))
    complete = b'data: '+json.dumps(event).encode()+b'\n\ndata: [DONE]\n\n'
    responses = iter([failed, complete])
    monkeypatch.setattr(c.model, 'response_bytes', lambda:next(responses))
    state = c.sockets(monkeypatch, 'none')
    def streaming_transport(store):
        runner = c.transport(store, ledger)
        runner.client.request_options = {'stream': True}
        return runner
    with store:
        transport = streaming_transport(store)
        with pytest.raises(LLMError):
            transport.obtain(call)
        with pytest.raises(CallOutcomeUnknown):
            transport.obtain(call)
        assert state['connects'] == 1
        recovery.recover_unknown_dispatch(store, call,
            reason='explicit replacement after captured stream failure',
            expected_state_sha256=store.head().sha256, clock=lambda: now[0], created_at=c.NOW)
        value = transport.obtain(call)
        assert json.loads(value[0]) == {'answer':'fixture'}
        assert state['connects'] == 2 and now[0] == 1005
        old = ModelCallJournal(store).record(call)
        new = ModelCallJournal(store).record(transport.last_call_id)
        assert old['phase'] == 'dispatched' and old['response_ref'] is None and old['usage'] is None
        assert new['phase'] == 'received' and new['request_ref'] == old['request_ref']
        diagnostic = recovery.transfer(store.view(), store.view().get('model_interruptions', call))
        assert base64.b64decode(diagnostic['partial_response_base64']) == failed
        assert diagnostic['errors'] == [dict(type='ProviderStreamError', errno=None)]
        assert ledger.receipt()['attempts'][0]['status'] == 'billing_uncertain'
        assert ledger.receipt()['attempts'][1]['status'] == 'completed'
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=c.CODECS, validators=c.VALIDATORS, writable=True) as store:
        assert streaming_transport(store).obtain(call) == value
        assert state['connects'] == 2 and len(ledger.receipt()['attempts']) == 2


@pytest.mark.parametrize('raw', [
    b'{"error":{"code":"401"}}', b'{"error":{"code":"429"}}', b'not JSON',
    b'data: {"choices":[{"delta":{"content":"scientific rejection"}}]}',
    b'data: [DONE]\n{"error":{"code":"500"}}',
    b'data:[DONE]\n{"error":{"code":"500"}}',
])
def test_stream_error_detection_does_not_retry_other_provider_or_model_output(raw):
    import base64
    from edara.llm.transfer_diagnostics import check_stream_error
    check_stream_error(raw)
    assert not recovery.retryable(dict(errors=[dict(type='ProviderStreamError')],
        http_status=200, phase='body', partial_response_base64=base64.b64encode(raw).decode()))


def test_tampered_interruption_bytes_rejected_before_replacement(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    c.sockets(monkeypatch, 'body_once')
    wait = recovery.wait_for_call
    def interrupt(row):
        if row.get('retry'): raise KeyboardInterrupt()
    monkeypatch.setattr(recovery, 'wait_for_call', interrupt)
    with store:
        interrupt_and_replace(store, ledger, call, now)
        with pytest.raises(KeyboardInterrupt): c.transport(store, ledger).obtain(call)
        row = store.view().get('model_interruptions', call)
        from edara.agent.store_v2 import ObjectRef
        ref = ObjectRef.parse(row['transfer_ref'])
        # Read verification rejects corruption without converting it to a retry.
        record = store._connection.execute('select blob_digest from objects where digest=?',(ref.sha256,)).fetchone()
        assert record is not None
        path = store._blob_path(record[0])
        path.write_bytes(b'corrupted transfer')
        monkeypatch.setattr(recovery, 'wait_for_call', wait)
        with pytest.raises(StateStoreError): c.transport(store, ledger).obtain(call)
        assert len(ledger.receipt()['attempts']) == 1


def test_joint_research_recovery_consumes_only_replacements_and_finishes_paper(tmp_path, monkeypatch, request):
    import base64
    import hashlib
    import api_research_fixture as flow
    import native_proposal_fixture as n
    import control_fixture
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.research_memory import context_query
    original_initialize = flow.initialize_task
    def configured(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['model_call_recovery'] = recovery.DEFAULT_POLICY
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        return original_initialize(store, root)
    monkeypatch.setattr(flow, 'initialize_task', configured)
    interrupted = set()
    targets = {'policy', 'review_design', 'revise_linked_design',
               'review_primary_analysis_code', 'review_scientific_results'}
    def wrapper(original):
        def obtain(self, key):
            current = self.journal.latest(key)
            key = current['call_id']
            request = self.journal.store.read_object(ObjectRef.parse(current['request_ref']))
            operation = request['operation_id']
            label = 'policy' if operation.startswith('policy:') else context_query(request)
            if label != 'policy': label = json.loads(label.split('\n<output_correction>',1)[0])['operation']
            if current['phase'] == 'prepared' and label in targets and label not in interrupted:
                interrupted.add(label)
                self.journal.dispatch(key)
                recovery.record_interruption(self.journal.store,dict(call_id=key,request_ref=current['request_ref'],
                    status='interrupted',model_request_write_started=True,phase='body',http_status=200,
                    errors=[{'type':'ConnectionResetError','errno':10054}],partial_response_base64=base64.b64encode(b'partial').decode(),
                    received_bytes=7,received_sha256=hashlib.sha256(b'partial').hexdigest()),clock=lambda:0)
                key = recovery.recover_unknown_dispatch(self.journal.store, key,
                    reason='explicit fixture replacement for the interrupted operation')
            return original(self,key)
        return obtain
    monkeypatch.setattr(n.ProposalTransport,'obtain',wrapper(n.ProposalTransport.obtain))
    monkeypatch.setattr(control_fixture.PolicyTransport,'obtain',wrapper(control_fixture.PolicyTransport.obtain))
    compiler, _ = flow.fake_compiler(monkeypatch, tmp_path)
    with flow.open_store(tmp_path / 'run') as store:
        loop, policy, subject, _ = flow.setup(store, compiler, revise=True)
        request.addfinalizer(loop.research_context.close)
        status = loop.run(clock=lambda: flow.NOW, policy_model=policy)
        assert status['status'] == 'completed', status
        assert interrupted == targets
        assert len(subject.calls) == 2
        assert store.verify()['verdict'] == 'passed'
