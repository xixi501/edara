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


@pytest.mark.parametrize('restart_at', [None, 'policy', 'compose_hypothesis', 'review_design'])
def test_native_loop_recovers_captured_policy_proposer_and_reviewer(tmp_path, monkeypatch, restart_at):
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
                if restart_at == label and not crashed:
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
            if restart_at is not None:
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
    if restart_at is not None:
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


@pytest.mark.parametrize('restart', [False, True])
def test_native_loop_jev_recovery_commits_complete_selection(tmp_path, monkeypatch, restart):
    import copy
    import io
    import time
    import evidence_fixture as evidence
    import test_agent_decisions as decisions
    from budget_fixture import _policy
    from edara.agent.atomization_planning import selected_materials
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.decision_transport import NativeDecisionModel
    from edara.agent.decisions import BASE_URL, MODEL, SERVICE, SELECTION_SCHEMA, service_config
    from edara.agent.passage_decisions import build_plan
    from edara.agent.research_evidence_skills import PASSAGE_RANK_CAPABILITY, PassageRankSkill
    from edara.agent.turn_state import pending_turn
    from edara.llm.budget import LLMBudgetLedger, policy_sha256
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, load_network_policy

    setting = service_config()
    setting['max_questions'] = 4  # Exercise several complete batches in one selected invocation.
    billing = _policy(max_calls=100, max_tokens=3000000, max_cost=1000000)
    billing['pricing'] = [dict(base_url=BASE_URL, model=MODEL,
        response_model_aliases=setting['response_models'], input_microusd_per_million_tokens=42000,
        output_microusd_per_million_tokens=0, source_checked_on='2026-09-29',
        source_url='https://openrouter.ai/typesafe/jev-1.13')]
    initialize = flow.initialize_task

    def initialize_jev(store, root):
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        # The surrounding native roles are free fixture transports, but the
        # priced run summary still needs an explicit price for each identity.
        for role in auth['roles'].values():
            identity = (role['base_url'], role['identity']['model_id'])
            if not any((row['base_url'], row['model']) == identity for row in billing['pricing']):
                billing['pricing'].append(dict(base_url=identity[0], model=identity[1],
                    response_model_aliases=[identity[1]], input_microusd_per_million_tokens=0,
                    output_microusd_per_million_tokens=0, source_checked_on='2026-09-29',
                    source_url='https://offline.invalid/pricing'))
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config.update(billing_policy=billing, model_call_recovery=dict(recovery.AUTOMATIC_POLICY))
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth.update(schema_version='edara.agent-model-authorization/v2', services={SERVICE: setting},
                    billing_policy_sha256=policy_sha256(billing))
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(auth)).as_dict()
        root['permission_ceiling']['network'] = True
        return initialize(store, root)

    monkeypatch.setattr(flow, 'initialize_task', initialize_jev)
    monkeypatch.setattr(evidence.Parser, 'parse', lambda self, path: dict(document_text='\n\n'.join(
        f'# Section {i}\n' + (f'Calibration risk source {i}. ' * 110) for i in range(9)),
        error_code=None, page_count=9, parser='fixture-parser', parser_version='1.0', status='parsed'))
    now, sent = [time.time()], []
    original_wait = recovery.wait_for_call
    monkeypatch.setattr(recovery, 'wait_for_call', lambda call: original_wait(call,
        clock=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay)))

    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False

    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw)
            self.headers = {'Content-Length': str(len(raw))}

    def open_live(request, url, trace):
        assert url == BASE_URL + '/alpha/decisions'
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
            now[0] = time.time()
            if restart:
                raise KeyboardInterrupt('Jev process ended after dispatch, before response or diagnostic')
            raise TimeoutError('Injected Jev disconnect after dispatch')
        return Response(json.dumps(decisions.answer(payload)).encode())

    def assemble(store, *, initialize):
        loop, policy, subject, _ = flow.setup(store, tmp_path/'unused',
                                            target='proposal-prefix', initialize=initialize)
        # Pick free question-based ranking instead of an explicitly complete section.
        policy.transport.choose_action = lambda view, default: next((action for action in view['legal_actions']
            if action['capability_id'] == PASSAGE_RANK_CAPABILITY and not selected_materials(action)), default)
        ledger = LLMBudgetLedger(billing, store.run_dir/'jev-budget.json')
        LLMClient.configure_budget(ledger)
        client = LLMClient(BASE_URL, 'fixture-key', model=MODEL, api_key_env='JEV', max_retries=0,
            network_policy=RawPolicy(**load_network_policy({'network': {'mode': 'strict'}}).__dict__),
            billing_mode='priced')
        monkeypatch.setattr(client, '_open_live', open_live)
        selector = NativeDecisionModel(ModelCallJournal(store), client=client, ledger=ledger, setting=setting)
        workspace = loop.registry.resolve(PASSAGE_RANK_CAPABILITY).workspace
        loop.registry._skills[PASSAGE_RANK_CAPABILITY] = PassageRankSkill(workspace, selector)
        loop.model_ports = (*loop.model_ports, selector)
        return loop, policy, subject, selector

    def reach_first_send(loop, policy):
        for _ in range(100):
            status = loop.step(created_at=flow.NOW, policy_model=policy)
            assert status['status'] == 'running', status
            if sent:
                return
        pytest.fail('The native fixture did not reach free Jev passage selection.')

    def finish_selection(store, loop, policy, subject, selector, invocation, turn_id, plan, original, unknown):
        identifier = invocation['invocation_id']
        for _ in range(4):
            if store.view().reference('executions', identifier) is not None:
                break
            assert pending_turn(store.view())['turn_id'] == turn_id
            state = loop.step(created_at=flow.NOW, policy_model=policy)
            assert state['status'] == 'running', state
        execution = store.view().get('executions', identifier)
        assert execution is not None and execution['skill_result']['status'] == 'completed'
        assert store.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation'] == invocation
        assert pending_turn(store.view()) is None
        assert store.view().reference('turn_outcomes', turn_id) == store.view().reference('executions', identifier)
        decision = next(selector.journal.store.read_object(store.object_ref(sha))
            for sha in execution['skill_result']['output_artifact_sha256']
            if store.object_ref(sha).object_schema == SELECTION_SCHEMA)
        assert decision['plan'] == plan and decision['invocation_id'] == identifier
        assert len(plan['batches']) >= 2
        assert sent == [plan['batches'][0]['payload'], *[batch['payload'] for batch in plan['batches']]]
        rows = [ModelCallJournal(store).record(key) for key in decision['call_ids']]
        assert len(rows) == len(plan['batches'])
        replaced = [row for row in rows if row.get('retry')]
        assert len(replaced) == 1 and replaced[0]['retry']['index'] == 1
        assert replaced[0]['request_ref'] == original['request_ref']
        assert ModelCallJournal(store).record(original['call_id'])['phase'] == 'dispatched'
        committed = store.view().version_ref('executions', identifier)
        assert all(row['phase'] == 'committed' and
                   store.view().version_ref('model_calls', row['call_id']) == committed for row in rows)
        for paper in plan['papers']:
            candidates = paper['candidate_ids']
            assert len(candidates) > 6
            assert set(decision['scores'][paper['chunk_index_sha256']]) == set(candidates)
            selection = next(store.read_object(store.object_ref(sha)) for sha in decision['selections']
                if store.read_object(store.object_ref(sha))['chunk_index_sha256'] == paper['chunk_index_sha256'])
            assert len(selection['selected_chunk_ids']) == 6
            assert set(selection['selected_chunk_ids']) <= set(candidates)
        attempts = copy.deepcopy(selector.ledger.receipt()['attempts'])
        assert attempts[0] == unknown and attempts[0]['status'] == 'billing_uncertain'
        assert len(attempts) == len(sent) == len(plan['batches']) + 1
        assert all(item['status'] == 'completed' for item in attempts[1:])
        before = store.head()
        selector.bind_execution(identifier)
        selector.call(plan, 0)  # Saved answer settlement is idempotent after atomic consumption.
        loop.resume(created_at=flow.NOW, verify=False)
        loop.resume(created_at=flow.NOW, verify=False)
        assert store.head() == before and selector.ledger.receipt()['attempts'] == attempts
        assert len(sent) == len(attempts)
        assert not subject.calls and not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'

    path = tmp_path/'run'
    LLMClient.clear_budget()
    try:
        with flow.open_store(path) as store:
            loop, policy, subject, selector = assemble(store, initialize=True)
            codecs, validators = tuple(store._codecs.values()), dict(store._validators)
            try:
                if restart:
                    with pytest.raises(KeyboardInterrupt):
                        reach_first_send(loop, policy)
                else:
                    reach_first_send(loop, policy)
                assert len(sent) == 1 and not subject.calls
                turn = pending_turn(store.view())
                prepared = store.view().get('turn_invocations', turn['turn_id'])
                invocation = prepared['invocation']
                original = next(store.read_object(ref) for _, ref in store.view().references('model_calls')
                    if store.read_object(ref)['phase'] == 'dispatched')
                request = store.read_object(ObjectRef.parse(original['request_ref']))
                capsule = store.read_object(ObjectRef.parse(request['context_ref']))
                assert capsule['role'] == SERVICE
                plan = build_plan(loop.registry.resolve(PASSAGE_RANK_CAPABILITY).workspace, invocation, setting)
                assert capsule['plan'] == plan and plan['batches'][0]['payload'] == sent[0]
                unknown = copy.deepcopy(selector.ledger.receipt()['attempts'][0])
                assert unknown['status'] == 'billing_uncertain'
                assert store.view().reference('executions', invocation['invocation_id']) is None
                if restart:
                    assert not store.view().references('model_replacement_authorizations')
                else:
                    assert len(store.view().references('model_replacement_authorizations')) == 1
                    finish_selection(store, loop, policy, subject, selector, invocation, turn['turn_id'], plan, original, unknown)
            finally:
                loop.research_context.close()
        if restart:
            LLMClient.clear_budget()
            with AgentStateStoreV2.open(path, codecs=codecs, validators=validators, writable=True) as store:
                loop, policy, subject, selector = assemble(store, initialize=False)
                try:
                    loop.resume(created_at=flow.NOW)
                    finish_selection(store, loop, policy, subject, selector, invocation, turn['turn_id'], plan, original, unknown)
                finally:
                    loop.research_context.close()
    finally:
        LLMClient.clear_budget()
