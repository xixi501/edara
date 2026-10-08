import copy
import io
import json
from unittest.mock import patch

import pytest

from edara.agent.decisions import (SERVICE, MODEL, BASE_URL, CAPSULE_CODEC, SELECTION_CODEC,
    DecisionFailure, service_config, scores, provider_usage)
from edara.agent.passage_decisions import payload_for, select_ids
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError


def answer(payload, value=3):
    return dict(model=MODEL, answers={key: dict(type='score', score=value, confidence=1,
        probabilities={str(i): int(i == value) for i in range(5)},
        legend={str(i): text for i, text in enumerate(q['criteria'])}) for key, q in payload['questions'].items()},
        usage=dict(input_tokens=120, output_tokens=40, cost=0.00000504))


def chunks(n=9):
    return [dict(chunk_id=f'chunk-{i:03d}', section=f'Section {i}', text='risk calibration ' + str(i)) for i in range(n)]


def test_typed_scores_and_complete_candidate_reduction():
    pool = chunks()
    payload = payload_for('risk calibration', pool)
    response = answer(payload)
    assert len(scores(response, payload)) == len(pool)
    ranking = {c['chunk_id']: i for i, c in enumerate(pool)}
    assert set(select_ids(pool, 'risk calibration', ranking)) == {c['chunk_id'] for c in pool[-6:]}
    with pytest.raises(DecisionFailure, match='complete'):
        select_ids(pool, 'risk', {pool[0]['chunk_id']: 1})
    assert select_ids(pool[:4], 'risk', {}) == [c['chunk_id'] for c in pool[:4]]


def test_independently_rounded_provider_distribution_does_not_rewrite_score():
    payload = payload_for('risk', chunks(1))
    response = answer(payload)
    item = response['answers']['c0000']
    item.update(score=1.95, probabilities={'0':0.01,'1':0.25,'2':0.55,'3':0.17,'4':0.02})
    assert scores(response, payload) == {'c0000':1.95}
    item['score'] = 2.2
    with pytest.raises(DecisionFailure):
        scores(response,payload)


@pytest.mark.parametrize('failure', ['missing', 'extra', 'boolean', 'nan', 'distribution', 'legend', 'confidence'])
def test_invalid_typed_answers_fail_without_default_scores(failure):
    payload = payload_for('risk', chunks())
    value = answer(payload)
    item = value['answers']['c0000']
    if failure == 'missing':
        del value['answers']['c0000']
    elif failure == 'extra':
        value['answers']['invented'] = item
    elif failure == 'boolean':
        item['score'] = True
    elif failure == 'nan':
        item['score'] = float('nan')
    elif failure == 'distribution':
        item['probabilities']['0'] = 0.3
    elif failure == 'legend':
        item['legend']['0'] = 'changed rubric'
    else:
        del item['confidence']
    with pytest.raises(DecisionFailure):
        scores(value, payload)
    assert provider_usage(b'{"usage": {}}') is None


def native_fixture(tmp_path, *, max_cost=1000000):
    import evidence_fixture as f
    from budget_fixture import _policy
    from edara.agent.connection_recovery import CODEC, validate_recovery_transition
    from edara.agent.network_state import NETWORK_CODEC, validate_network_transition
    from edara.agent.run_control import CONTROL_CODECS, CONFIG_SCHEMA, control_batch, validate_control_transition
    from edara.agent.research_context import validate_native_context_transition
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.contracts import canonical_json_bytes
    from edara.llm.budget import policy_sha256, LLMBudgetLedger
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, NetworkMode
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.decision_transport import NativeDecisionModel
    from edara.agent.research_evidence_skills import PassageRankSkill
    setting = service_config()
    policy = _policy(max_calls=100, max_tokens=3000000, max_cost=max_cost)
    policy['pricing'] = [dict(base_url=BASE_URL, model=MODEL, response_model_aliases=setting['response_models'],
        input_microusd_per_million_tokens=42000, output_microusd_per_million_tokens=0,
        source_checked_on='2026-09-29', source_url='https://openrouter.ai/typesafe/jev-1.13')]
    codecs = (*f.CODECS, CAPSULE_CODEC, SELECTION_CODEC, CODEC, NETWORK_CODEC, *CONTROL_CODECS)
    def active_control(view, batch):
        # The synthetic evidence prefix predates live run control. Exercise the
        # complete production validator from the explicit native boundary onward.
        if view.get('run_control', 'current') is not None or any(u.collection == 'run_control' for u in batch.updates):
            validate_control_transition(view, batch)
    validators = f.VALIDATORS | dict(connection=validate_recovery_transition,
        network=validate_network_transition, native_context=validate_native_context_transition, control=active_control)
    store = AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=validators, source_manifest={'fixture': 'native Decisions'})
    original = f.payload

    def payload(store, **kwargs):
        root = original(store, **kwargs)
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth.update(schema_version='edara.agent-model-authorization/v2', services={SERVICE: setting},
                    billing_policy_sha256=policy_sha256(policy))
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        config = dict(billing_policy=policy, control=dict(schema_version=CONFIG_SCHEMA, target='evidence-prefix',
            limits=dict(max_steps=100, max_executor_calls=100, max_network_requests=100, max_download_bytes=10000000)))
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        root['hard_budget']['max_cost_microusd'] = policy['max_cost_microusd']
        root['permission_ceiling']['network'] = True
        return root

    initialize = f.initialize_task
    def initialize_fixture(store, task):
        task['hard_budget'].update(max_input_tokens=1000000, max_output_tokens=100000, max_plan_deltas=1000)
        return initialize(store, task)

    with patch.object(f, 'payload', payload), patch.object(f, 'initialize_task', initialize_fixture):
        registry, reviewer, _ = f.setup(store, initialize=True)
    ledger = LLMBudgetLedger(policy, tmp_path / 'model-budget.json')
    LLMClient.configure_budget(ledger)

    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False

    from edara.network_policy import load_network_policy
    client = LLMClient(BASE_URL, 'fixture-key', model=MODEL, api_key_env='JEV', max_retries=0,
                       network_policy=RawPolicy(**load_network_policy({'network': {'mode': 'strict'}}).__dict__), billing_mode='priced')
    selector = NativeDecisionModel(ModelCallJournal(store), client=client, ledger=ledger, setting=setting)
    registry._skills['literature.passage.rank'] = PassageRankSkill(registry.resolve('literature.passage.rank').workspace, selector)
    return store, registry, reviewer, selector


@pytest.mark.parametrize('failure', ['none', 'after_save', 'unknown_send', 'identity', 'missing_usage', 'score', 'budget', 'missing_batch'])
def test_native_decisions_source_binding_receipt_resume_and_atomic_selection(tmp_path, monkeypatch, failure):
    import evidence_fixture as f
    from edara.agent.research_evidence_skills import PASSAGE_RANK_CAPABILITY
    from edara.agent.passage_decisions import build_plan
    from edara.agent.research_execution_state import prepare_research_execution_batch
    from edara.llm.client import LLMClient
    with patch.object(f.Parser, 'parse', lambda self, path: dict(document_text='\n\n'.join(
            f'# Section {i}\n' + (f'Calibration risk correction source {i}. ' * 110) for i in range(9)),
            error_code=None, page_count=9, parser='fixture-parser', parser_version='1.0', status='parsed')):
        store, registry, reviewer, selector = native_fixture(tmp_path, max_cost=1 if failure == 'budget' else 1000000)
        try:
            for _ in range(30):
                skill, call, prepared = f.next_invocation(store, registry)
                if call['capability_id'] == PASSAGE_RANK_CAPABILITY:
                    break
                f.execute(store, skill, call, prepared, reviewer)
            else:
                pytest.fail('Fixture did not reach the existing passage entrypoint.')
            from edara.agent.run_control import control_batch
            store.commit(store.head(), control_batch(store, status='running', reason_code='initialized', created_at=f.NOW))
            selector.bind_execution(call['invocation_id'])
            plan = build_plan(skill.workspace, call, selector.setting)
            assert plan['batches']
            requests = []

            class Response(io.BytesIO):
                status = 200
                def __init__(self, raw):
                    super().__init__(raw)
                    self.headers = {'Content-Length': str(len(raw))}

            def open_live(request, url, trace):
                assert url == BASE_URL + '/alpha/decisions'
                value = json.loads(request.data)
                assert set(value) == {'model', 'state', 'questions'}
                trace.recovery.before_attempt()
                trace.begin()
                trace.finish('success')
                trace.recovery.finish('success')
                trace.before_write()
                trace.request_write_started = True
                requests.append(value)
                if failure == 'unknown_send':
                    raise TimeoutError('Injected unknown send')
                response = answer(value)
                if failure == 'identity':
                    response['model'] = 'unexpected-model'
                elif failure == 'missing_usage':
                    response.pop('usage')
                elif failure == 'score':
                    response['answers'].pop('c0000')
                return Response(json.dumps(response).encode())

            monkeypatch.setattr(selector.client, '_open_live', open_live)
            if failure == 'budget':
                from edara.agent.model_budget_state import ModelBudgetExceeded
                with pytest.raises(ModelBudgetExceeded):
                    skill.execute(call)
                assert not requests
                return
            if failure == 'after_save':
                save = selector.journal.save_response
                def interrupted(*args, **kwargs):
                    save(*args, **kwargs)
                    raise InterruptedError('Injected interruption after durable response')
                monkeypatch.setattr(selector.journal, 'save_response', interrupted)
                with pytest.raises(InterruptedError):
                    skill.execute(call)
                monkeypatch.setattr(selector.journal, 'save_response', save)
                selector.bind_execution(call['invocation_id'])
            if failure in {'identity', 'missing_usage', 'score', 'unknown_send'}:
                from edara.agent.call_journal import CallOutcomeUnknown
                with pytest.raises((DecisionFailure, TimeoutError)):
                    skill.execute(call)
                before = selector.ledger.receipt()['totals']['attempted_calls']
                selector.bind_execution(call['invocation_id'])
                with pytest.raises((DecisionFailure, CallOutcomeUnknown)):
                    skill.execute(call)
                assert len(requests) == before == 1
                assert selector.ledger.receipt()['totals']['attempted_calls'] == before
                assert store.view().reference('executions', call['invocation_id']) is None
                return
            result = skill.execute(call)
            count = len(requests)
            assert count == len(plan['batches'])
            selector.bind_execution(call['invocation_id'])
            repeated = skill.execute(call)
            assert repeated == result and len(requests) == count
            if failure == 'missing_batch':
                from edara.agent.decisions import SELECTION_SCHEMA
                decision_sha = next(sha for sha in result['output_artifact_sha256']
                    if skill.workspace.read_json(sha)['schema_version'] == SELECTION_SCHEMA)
                decision = skill.workspace.read_json(decision_sha)
                decision['call_ids'].pop()
                changed = skill.workspace.write_json(decision)['sha256']
                result['output_artifact_sha256'] = [changed if sha == decision_sha else sha for sha in result['output_artifact_sha256']]
                result = skill._complete(call, reason=result['reason_code'], outputs=result['outputs'],
                    artifacts=result['output_artifact_sha256'], usage=result['usage'])
                batch = prepare_research_execution_batch(store, prepared_ref=prepared, result=result)
                with pytest.raises(StateStoreError, match='required batch'):
                    f.commit_batch(store, batch, selector.call_ids)
                assert all(selector.journal.record(key)['phase'] == 'received' for key in selector.call_ids)
                return
            batch = prepare_research_execution_batch(store, prepared_ref=prepared, result=result)
            f.commit_batch(store, batch, selector.call_ids)
            assert all(selector.journal.record(key)['phase'] == 'committed' for key in selector.call_ids)
            assert selector.ledger.receipt()['totals']['attempted_calls'] == count
            assert store.verify()['verdict'] == 'passed'
        finally:
            store.close()
            LLMClient.clear_budget()


def test_complete_pool_batching_ties_and_oversized_passage(monkeypatch):
    from edara.agent import passage_decisions as passages
    from edara.agent.research_evidence_skills import _rank_chunks
    pool = chunks(37)
    source = dict(parsed_sha256='a'*64, chunk_index_sha256='b'*64, chunks=pool)
    monkeypatch.setattr(passages, 'source_candidates', lambda *_: (None, 'risk', None, [source]))
    monkeypatch.setattr('edara.agent.evidence_need_context.workspace_context',lambda *_:None)
    invocation = dict(invocation_id='fixture', source_state_ref={}, inputs={})
    plan = passages.build_plan(None, invocation, service_config())
    batches = [list(b['payload']['state']['candidates'].values()) for b in plan['batches']]
    assert [len(b) for b in batches] == [16, 16, 5]
    assert [c['chunk_id'] for b in batches for c in b] == [c['chunk_id'] for c in pool]
    tied = {c['chunk_id']: 3 for c in pool}
    assert select_ids(pool, 'risk', tied) == _rank_chunks(pool, 'risk', limit=6)
    pool[20]['text'] = 'x'*25000
    with pytest.raises(DecisionFailure, match='complete passage'):
        passages.build_plan(None, invocation, service_config())


def test_evidence_context_reaches_jev_or_explicitly_retains_complete_source(monkeypatch):
    from edara.agent import passage_decisions as passages
    from edara.agent.evidence_need_context import audit_context
    pool=chunks(9)
    source=dict(parsed_sha256='a'*64,chunk_index_sha256='b'*64,chunks=pool)
    context=dict(original_materials=[dict(opinions=['joint obligation'],evidence=['one','two'])],prior_attempts=[])
    monkeypatch.setattr(passages,'source_candidates',lambda *_:(None,'risk',None,[source]))
    monkeypatch.setattr('edara.agent.evidence_need_context.workspace_context',lambda *_:context)
    monkeypatch.setattr('edara.agent.evidence_need_context.bound_context',lambda *_:context)
    invocation=dict(invocation_id='fixture',source_state_ref={},inputs={})
    plan=passages.build_plan(None,invocation,service_config())
    assert plan['input_route']['mode']=='jev'
    payload=plan['batches'][0]['payload']
    assert payload['state']['evidence_request_context']==context
    audit_context(None,None,[],payload=payload)
    changed=copy.deepcopy(payload)
    changed['state']['evidence_request_context']['original_materials'][0]['evidence'].pop()
    with pytest.raises(StateStoreError,match='complete bound'):
        audit_context(None,None,[],payload=changed)
    context['original_materials'].append(dict(text='x'*30000))
    plan=passages.build_plan(None,invocation,service_config())
    assert plan['input_route']['mode']=='complete_source' and not plan['batches']
    assert plan['input_route']['source_context']==context
    assert select_ids(pool,'risk',{},complete_source=True)==[row['chunk_id'] for row in pool]
