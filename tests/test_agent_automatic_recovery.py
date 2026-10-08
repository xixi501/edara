"""Frozen automatic recovery reuses durable calls without replaying experiments."""
import base64
import errno
import hashlib
import json
import pytest
import test_agent_model_recovery as r
from edara.agent import model_recovery as recovery
from edara.agent.call_journal import ModelCallJournal
from edara.agent.run_control import control_batch
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateStoreError, StateUpdate
from edara.errors import LLMError


def setup(tmp_path, monkeypatch, **kwargs):
    return r.setup(tmp_path, monkeypatch,
                   extra_config={'model_call_recovery': dict(recovery.AUTOMATIC_POLICY)}, **kwargs)


def pause(store):
    store.commit(store.head(), control_batch(store, status='paused', reason_code='user_paused', created_at=r.c.NOW))


def resume(store):
    store.commit(store.head(), control_batch(store, status='running', reason_code='resumed', created_at=r.c.NOW))


def diagnostic(store, call, *, status=None, error='TimeoutError', partial=b'partial'):
    value = ModelCallJournal(store).record(call)
    return dict(call_id=call, request_ref=value['request_ref'], status='interrupted',
                model_request_write_started=True, phase='body', http_status=status,
                errors=[{'type': error, 'errno': None}],
                partial_response_base64=base64.b64encode(partial).decode(),
                received_bytes=len(partial), received_sha256=hashlib.sha256(partial).hexdigest())


@pytest.fixture(autouse=True)
def clear_budget():
    r.LLMClient.clear_budget()
    yield
    r.LLMClient.clear_budget()


def test_v2_fixed_cap_and_v1_manual_policy():
    assert recovery.validate_policy(recovery.DEFAULT_POLICY)['schema_version'] == recovery.POLICY_SCHEMA
    assert recovery.validate_policy(recovery.AUTOMATIC_POLICY)['schema_version'] == recovery.POLICY_SCHEMA_V2
    for delays in ([5], [5, 30, 30], [1, 2], []):
        with pytest.raises(StateStoreError):
            recovery.validate_policy(dict(recovery.AUTOMATIC_POLICY, retry_delays_seconds=delays))


def test_enable_paused_branch_is_explicit_idempotent_and_preserves_config(tmp_path, monkeypatch):
    store, ledger, call, now = r.setup(tmp_path, monkeypatch, enable_recovery=False)
    with store:
        ModelCallJournal(store).dispatch(call)
        assert recovery.auto_prepare(store, call)['status'] == 'disabled'
        with pytest.raises(StateStoreError, match='paused'):
            recovery.enable_recovery(store, reason='authorized')
        config = store.view().get('task', 'root')['config_capsule']
        pause(store)
        before = store.head()
        result = recovery.enable_recovery(store, reason='User authorized bounded automatic recovery.',
            expected_state_sha256=before.sha256, expected_state_ref=before.as_dict(), created_at=r.c.NOW)
        assert result['automatic_dispatch'] is False
        assert store.view().get('run_control', 'current')['status'] == 'paused'
        assert store.view().get('task', 'root')['config_capsule'] == config
        assert recovery.policy(store.view()) == recovery.AUTOMATIC_POLICY
        enabled = store.head()
        assert recovery.enable_recovery(store, reason='Repeated enable', created_at=r.c.NOW)['state_ref'] == enabled.as_dict()
        assert store.head() == enabled and not ledger.receipt()['attempts']
        assert recovery.auto_prepare(store, call)['status'] == 'paused'
        resume(store)
        replacement = recovery.auto_prepare(store, call, clock=lambda: now[0])
        assert replacement['replacement_index'] == 1
        assert store.verify()['verdict'] == 'passed'


def test_stale_enable_rejected_without_authorization_write(tmp_path, monkeypatch):
    store, _, _, _ = r.setup(tmp_path, monkeypatch)
    with store:
        pause(store)
        before = store.head()
        with pytest.raises(StateStoreError, match='changed'):
            recovery.enable_recovery(store, reason='authorized', expected_state_sha256='0' * 64)
        assert store.head() == before and not store.view().references('model_recovery')


def test_automatic_exhaustion_reopen_keeps_three_calls_and_unknown_charges(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    sockets = r.c.sockets(monkeypatch, 'body')
    with store:
        for index in range(3):
            with pytest.raises(LLMError):
                r.c.transport(store, ledger).obtain(call)
            result = recovery.auto_prepare(store, call, clock=lambda: now[0])
            assert result['status'] == ('exhausted' if index == 2 else 'prepared')
            assert result['replacement_index'] == min(index + 1, 2)
        assert sockets['connects'] == 3 and len(ledger.receipt()['attempts']) == 3
        assert all(a['status'] == 'billing_uncertain' for a in ledger.receipt()['attempts'])
        before = store.head()
        assert recovery.auto_prepare(store, call)['status'] == 'exhausted'
        assert store.head() == before
        assert store.verify()['verdict'] == 'passed'
    with AgentStateStoreV2.open(tmp_path, codecs=r.c.CODECS, validators=r.c.VALIDATORS, writable=True) as reopened:
        assert recovery.auto_prepare(reopened, call)['status'] == 'exhausted'
        assert sockets['connects'] == 3 and len(reopened.view().references('model_calls')) == 3


def test_prepared_replacement_reopen_does_not_allocate_again(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    with store:
        ModelCallJournal(store).dispatch(call)
        first = recovery.auto_prepare(store, call, clock=lambda: now[0])
        captured = ModelCallJournal(store).record(first['call_id'])
        before = store.head()
        assert recovery.auto_prepare(store, call)['call_id'] == first['call_id']
        assert store.head() == before and captured['retry']['not_before'] == 1005
    with AgentStateStoreV2.open(tmp_path, codecs=r.c.CODECS, validators=r.c.VALIDATORS, writable=True) as reopened:
        again = recovery.auto_prepare(reopened, call)
        assert again['call_id'] == first['call_id']
        assert ModelCallJournal(reopened).record(again['call_id']) == captured
        assert len(reopened.view().references('model_calls')) == 2 and not ledger.receipt()['attempts']


@pytest.mark.parametrize('failure', ['headers_once', 'body_once'])
def test_automatic_preparation_preserves_request_response_and_budget(tmp_path, monkeypatch, failure):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    sockets = r.c.sockets(monkeypatch, failure)
    with store:
        original = ModelCallJournal(store).record(call)
        with pytest.raises(LLMError):
            r.c.transport(store, ledger).obtain(call)
        prepared = recovery.auto_prepare(store, call, clock=lambda: now[0])
        assert ModelCallJournal(store).record(prepared['call_id'])['request_ref'] == original['request_ref']
        result = r.c.transport(store, ledger).obtain(call)
        assert json.loads(result[0]) == {'answer': 'fixture'}
        assert recovery.auto_prepare(store, call)['status'] == 'saved'
        assert r.c.transport(store, ledger).obtain(call) == result
        assert sockets['connects'] == 2
        assert [a['status'] for a in ledger.receipt()['attempts']] == ['billing_uncertain', 'completed']
        assert store.verify()['verdict'] == 'passed'


def test_side_file_interruption_is_recovered_after_crash_before_event(tmp_path, monkeypatch):
    store, _, call, now = setup(tmp_path, monkeypatch)
    with store:
        ModelCallJournal(store).dispatch(call)
        raw = diagnostic(store, call, status=200)
        path = tmp_path / 'control' / 'model_transfers' / (call + '-connection-1.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding='utf-8')
        recovery.auto_prepare(store, call, clock=lambda: now[0])
        row = store.view().get('model_interruptions', call)
        assert recovery.transfer(store.view(), row) == raw
        assert path.read_text(encoding='utf-8') == json.dumps(raw)
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('failure', ['http', 'provider', 'complete', 'tampered',
                                     'legacy_http', 'legacy_complete', 'legacy_transient'])
def test_side_file_rejection_never_becomes_unknown(tmp_path, monkeypatch, failure):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    with store:
        ModelCallJournal(store).dispatch(call)
        raw = diagnostic(store, call, status=401, error='HTTPError', partial=b'')
        folder = 'model_transfers'
        if failure == 'provider':
            folder = 'provider_errors'
            raw = dict(call_id=call, request_ref=raw['request_ref'], diagnostics=[{'status_code': 401}])
        elif failure in {'complete', 'legacy_complete'}:
            raw.update(status='complete', http_status=200, errors=[], partial_response_base64=None)
        elif failure == 'tampered':
            raw['request_ref'] = dict(raw['request_ref'], sha256='0' * 64)
        if failure == 'legacy_transient':
            raw.update(http_status=None, errors=[{'type':'TimeoutError'}])
        if failure.startswith('legacy_'):
            raw.pop('model_request_write_started')
        path = tmp_path / 'control' / folder / (call + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding='utf-8')
        before = store.head()
        if failure == 'tampered':
            with pytest.raises(StateStoreError, match='another request'):
                recovery.auto_prepare(store, call)
        else:
            assert recovery.auto_prepare(store, call)['status'] == 'ineligible'
            with pytest.raises(StateStoreError, match='eligible transfer'):
                recovery.recover_unknown_dispatch(store, call, reason='cannot override evidence')
        assert store.head() == before and len(store.view().references('model_calls')) == 1
        assert not ledger.receipt()['attempts'] and not store.view().references('model_interruptions')


def test_v2_budget_failure_creates_no_interruption_or_replacement(tmp_path, monkeypatch):
    store, _, call, _ = setup(tmp_path, monkeypatch, call_limit=1)
    with store:
        ModelCallJournal(store).dispatch(call)
        before = store.head()
        with pytest.raises(r.ModelBudgetExceeded):
            recovery.auto_prepare(store, call)
        assert store.head() == before and not store.view().references('model_interruptions')


def test_frozen_config_snapshot_keeps_original_json_bytes(tmp_path, monkeypatch):
    store, _, _, _ = setup(tmp_path, monkeypatch)
    with store:
        snapshot = recovery.continuation_snapshot(store.view())
        raw = store.read_blob(ObjectRef.parse(snapshot['authority_ref']))
        assert base64.b64decode(snapshot['authority_base64']) == raw
        assert recovery._validate_snapshot(snapshot, run_id=store.run_id).sha256 == hashlib.sha256(raw).hexdigest()
        forged = dict(snapshot, authority=dict(snapshot['authority'], model_call_recovery=recovery.DEFAULT_POLICY))
        with pytest.raises(StateStoreError, match='bytes differ'):
            recovery._validate_snapshot(forged, run_id=store.run_id)


def test_connection_wait_pause_keeps_deadline_and_does_not_attempt(tmp_path, monkeypatch):
    from edara.agent.cooperative_pause import PauseRequested
    store, _, call, now = setup(tmp_path, monkeypatch)
    with store:
        waiting = r.unsent.ConnectionRecovery(store, call, clock=lambda: now[0], sleep=lambda n:now.__setitem__(0, now[0] + n))
        waiting.save(waiting.row() | dict(attempts=1, first_failure_at=1000, deadline=1600,
                                         next_attempt_at=1030, phase='waiting'))
        def check():
            if now[0] >= 1001:
                raise PauseRequested()
        monkeypatch.setattr('edara.agent.cooperative_pause.check_pause', check)
        before = store.head()
        with pytest.raises(PauseRequested):
            waiting.before_attempt()
        assert now[0] == 1001 and store.head() == before
        assert waiting.row()['deadline'] == 1600 and waiting.row()['attempts'] == 1


@pytest.mark.parametrize('error', [TimeoutError(), ConnectionResetError(), OSError(errno.ENETUNREACH, 'network')])
def test_transport_error_classifier_accepts_only_network_failures(error):
    assert recovery.is_recovery_error(error)
    wrapped = LLMError('transport failed')
    wrapped.__cause__ = error
    assert recovery.is_recovery_error(wrapped)


@pytest.mark.parametrize('error', [ValueError('invalid model'), StateStoreError('corrupt'),
                                  OSError(errno.ENOSPC, 'disk full'), RuntimeError('bug')])
def test_transport_error_classifier_does_not_hide_local_failures(error):
    assert not recovery.is_recovery_error(error)
    wrapped = LLMError('not a transport fault')
    wrapped.__cause__ = error
    assert not recovery.is_recovery_error(wrapped)



def test_prepared_replacement_offline_wait_does_not_spend_another_retry(tmp_path, monkeypatch):
    store, ledger, call, now = setup(tmp_path, monkeypatch)
    factory = r.unsent.ConnectionRecovery
    monkeypatch.setattr(r.unsent, 'ConnectionRecovery', lambda s,k:factory(s,k,
        clock=lambda:now[0], sleep=lambda n:now.__setitem__(0,now[0]+n)))
    r.c.sockets(monkeypatch, 'tcp_all')
    with store:
        ModelCallJournal(store).dispatch(call)
        first = recovery.auto_prepare(store, call, clock=lambda: now[0])
        with pytest.raises(r.unsent.ConnectionUnavailable):
            r.c.transport(store, ledger).obtain(call)
        saved = store.view().get('connection_recovery', first['call_id'])
        assert saved['phase'] == 'exhausted' and saved['deadline'] == 1605
        assert recovery.auto_prepare(store, call)['call_id'] == first['call_id']
        assert len(store.view().references('model_calls')) == 2
        assert len(ledger.receipt()['attempts']) == 1
    with AgentStateStoreV2.open(tmp_path, codecs=r.c.CODECS, validators=r.c.VALIDATORS, writable=True) as reopened:
        with pytest.raises(r.unsent.ConnectionUnavailable):
            r.c.transport(reopened, ledger).obtain(call)
        assert reopened.view().get('connection_recovery', first['call_id']) == saved
        assert recovery.auto_prepare(reopened, call)['replacement_index'] == 1
        assert len(ledger.receipt()['attempts']) == 1


def test_native_jev_replacement_keeps_candidate_pool_charges_and_saved_response(tmp_path, monkeypatch):
    import io
    import evidence_fixture as f
    import test_agent_decisions as d
    from edara.agent.decision_transport import NativeDecisionModel
    from edara.agent.passage_decisions import build_plan
    from edara.agent.research_evidence_skills import PASSAGE_RANK_CAPABILITY
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, *recovery.CODECS))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'model_recovery':recovery.validate_transition})
    monkeypatch.setattr(f.Parser, 'parse', lambda self,path:dict(document_text='\n\n'.join(
        f'# Section {i}\n' + (f'Calibration risk source {i}. ' * 110) for i in range(9)),
        error_code=None, page_count=9, parser='fixture-parser', parser_version='1.0', status='parsed'))
    store, registry, reviewer, selector = d.native_fixture(tmp_path)
    now = [1000.0]
    original_wait = recovery.wait_for_call
    monkeypatch.setattr(recovery, 'wait_for_call', lambda call:original_wait(call, clock=lambda:now[0],
        sleep=lambda n:now.__setitem__(0,now[0]+n)))
    original_record = recovery.record_interruption
    monkeypatch.setattr(recovery, 'record_interruption', lambda s,v:original_record(s,v,clock=lambda:now[0]))
    sent = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw)
            self.headers = {'Content-Length':str(len(raw))}
    def open_live(request, url, trace):
        payload = json.loads(request.data)
        trace.recovery.before_attempt()
        trace.begin()
        trace.finish('success')
        trace.recovery.finish('success')
        trace.before_write()
        trace.request_write_started = True
        trace.stage('response_headers')
        sent.append(payload)
        if len(sent) == 1:
            raise TimeoutError('Injected Jev disconnect after dispatch')
        return Response(json.dumps(d.answer(payload)).encode())
    monkeypatch.setattr(selector.client, '_open_live', open_live)
    with store:
        for _ in range(30):
            skill, call, prepared = f.next_invocation(store, registry)
            if call['capability_id'] == PASSAGE_RANK_CAPABILITY:
                break
            f.execute(store, skill, call, prepared, reviewer)
        else:
            pytest.fail('Fixture did not reach passage selection')
        store.commit(store.head(), control_batch(store, status='running', reason_code='initialized', created_at=f.NOW))
        pause(store)
        recovery.enable_recovery(store, reason='Authorized Jev recovery fixture.', created_at=f.NOW)
        resume(store)
        selector.bind_execution(call['invocation_id'])
        plan = build_plan(skill.workspace, call, selector.setting)
        baseline = recovery.delivery_status(store.view())
        with pytest.raises(TimeoutError):
            skill.execute(call)
        old = next(row for _, row in recovery.active_calls(store.view()) if row['phase'] == 'dispatched')
        replacement = recovery.auto_prepare(store, old['call_id'], clock=lambda:now[0])
        assert replacement['status'] == 'prepared'
        assert ModelCallJournal(store).record(replacement['call_id'])['request_ref'] == old['request_ref']
        prepared_counts = recovery.delivery_status(store.view())
        assert prepared_counts['replacement_requests'] == baseline['replacement_requests'] + 1
        assert prepared_counts['replacement_dispatches'] == baseline['replacement_dispatches']
        assert prepared_counts['prepared_requests'] == baseline['prepared_requests'] + 1
        selector.bind_execution(call['invocation_id'])
        first_answer = selector.call(plan, 0)
        first_counts = recovery.delivery_status(store.view())
        assert len(sent) == 2
        for field, extra in {'connection_attempts':2, 'recorded_model_dispatches':2,
                             'unresolved_model_dispatches':1, 'replacement_requests':1,
                             'replacement_dispatches':1, 'saved_responses':1,
                             'saved_responses_pending_consumption':1}.items():
            assert first_counts[field] == baseline[field] + extra
        assert first_counts['prepared_requests'] == baseline['prepared_requests']
        assert first_counts['committed_output_reuses'] == baseline['committed_output_reuses']
        assert first_counts['same_call_response_replays'] == 'unknown'
        before_replay = store.head()
        assert selector.call(plan, 0) == first_answer
        assert recovery.delivery_status(store.view()) == first_counts
        assert store.head() == before_replay and len(sent) == 2
        selector.bind_execution(call['invocation_id'])
        result = skill.execute(call)
        assert sent[0] == sent[1] == plan['batches'][0]['payload']
        assert len(sent) == len(plan['batches']) + 1
        attempts = selector.ledger.receipt()['attempts']
        assert attempts[0]['status'] == 'billing_uncertain'
        assert all(a['status'] == 'completed' for a in attempts[1:])
        count = len(sent)
        final_counts = recovery.delivery_status(store.view())
        selector.bind_execution(call['invocation_id'])
        assert skill.execute(call) == result and len(sent) == count
        assert recovery.delivery_status(store.view()) == final_counts
        assert store.verify()['verdict'] == 'passed'
        codecs, validators = tuple(store._codecs.values()), store._validators
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=validators, writable=True) as reopened:
        selector2 = NativeDecisionModel(ModelCallJournal(reopened), client=selector.client,
                                       ledger=selector.ledger, setting=selector.setting)
        selector2.bind_execution(call['invocation_id'])
        selector2.call(plan, 0)
        assert len(sent) == count and selector.ledger.receipt()['attempts'] == attempts
        assert recovery.delivery_status(reopened.view()) == final_counts



def test_enabling_v2_does_not_reset_existing_manual_replacement_chain(tmp_path, monkeypatch):
    store, ledger, call, now = r.setup(tmp_path, monkeypatch)
    with store:
        current = call
        for _ in range(2):
            ModelCallJournal(store).dispatch(current)
            current = recovery.recover_unknown_dispatch(store, current, reason='Explicit legacy fixture recovery.',
                                                         clock=lambda:now[0])
        ModelCallJournal(store).dispatch(current)
        before_usage = r.model_budget_usage(store.view())
        pause(store)
        recovery.enable_recovery(store, reason='Enable automatic recovery without refreshing allowance.', created_at=r.c.NOW)
        resume(store)
        assert recovery.auto_prepare(store, call)['status'] == 'exhausted'
        assert r.model_budget_usage(store.view()) == before_usage
        assert len(store.view().references('model_calls')) == 3 and not ledger.receipt()['attempts']
        assert store.verify()['verdict'] == 'passed'



@pytest.mark.parametrize('automatic', [False, True])
@pytest.mark.parametrize('kind,reason', [
    ('provider', 'model_provider_rejected'),
    ('http_transfer', 'model_provider_rejected'),
    ('complete', 'model_response_not_persisted'),
    ('permanent', 'model_transfer_not_recoverable'),
    ('legacy', 'model_transfer_diagnostic_incomplete'),
])
def test_loop_restores_known_failure_diagnosis_instead_of_unknown(tmp_path, monkeypatch, automatic, kind, reason):
    from edara.agent.native_loop import NativeResearchLoop
    store, ledger, call, _ = (setup(tmp_path, monkeypatch) if automatic else r.setup(tmp_path, monkeypatch))
    with store:
        ModelCallJournal(store).dispatch(call)
        raw = diagnostic(store, call, status=200)
        folder = 'model_transfers'
        if kind == 'provider':
            folder = 'provider_errors'
            raw = dict(call_id=call, request_ref=raw['request_ref'], diagnostics=[dict(
                call_id='call-0001', http_status=401, error_category='authentication_error')],
                response_body_sample_base64=base64.b64encode(b'Unauthorized').decode())
        elif kind == 'http_transfer':
            raw.update(http_status=503, errors=[{'type':'HTTPError', 'errno':None}])
        elif kind == 'complete':
            raw.update(status='complete', errors=[], partial_response_base64=None)
        elif kind == 'permanent':
            raw['errors'] = [{'type':'SSLCertVerificationError', 'errno':None}]
        else:
            raw.pop('model_request_write_started')
        path = tmp_path / 'control' / folder / (call + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding='utf-8')
        before_usage = r.model_budget_usage(store.view())
        before_receipt = ledger.receipt()
        loop = object.__new__(NativeResearchLoop)
        loop.store = store
        result = loop._recover_pending_models(created_at=r.c.NOW)
        assert result['status'] == 'paused' and result['reason_code'] == reason
        control = store.view().get('run_control', 'current')
        restored = json.loads(control['diagnostic']['message'])
        assert restored['call_id'] == call and restored['original_diagnostic'] == raw
        assert ModelCallJournal(store).record(call)['phase'] == 'dispatched'
        paused_head = store.head()
        assert loop._recover_pending_models(created_at=r.c.NOW) is None
        assert store.head() == paused_head
        loop.resume(created_at=r.c.NOW, verify=False)
        again = loop._recover_pending_models(created_at=r.c.NOW)
        assert again['reason_code'] == reason
        assert store.view().get('run_control', 'current')['diagnostic'] == control['diagnostic']
        assert len(store.view().references('model_calls')) == 1
        assert not store.view().references('model_replacement_authorizations')
        assert not store.view().references('network_operations')
        assert r.model_budget_usage(store.view()) == before_usage and ledger.receipt() == before_receipt
        assert path.read_text(encoding='utf-8') == json.dumps(raw)
        assert store.verify()['verdict'] == 'passed'


def test_invalid_failure_bytes_are_not_reclassified_as_a_provider_rejection(tmp_path, monkeypatch):
    from edara.agent.native_loop import NativeResearchLoop
    store, _, call, _ = setup(tmp_path, monkeypatch)
    with store:
        ModelCallJournal(store).dispatch(call)
        raw = diagnostic(store, call, status=401, error='HTTPError')
        raw['received_sha256'] = 'f' * 64
        path = tmp_path / 'control' / 'model_transfers' / (call + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding='utf-8')
        loop = object.__new__(NativeResearchLoop)
        loop.store = store
        before = store.head()
        with pytest.raises(StateStoreError, match='bytes differ'):
            loop._recover_pending_models(created_at=r.c.NOW)
        assert store.head() == before and len(store.view().references('model_calls')) == 1
