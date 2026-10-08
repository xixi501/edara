"""Source-complete dimension views and bounded UTF-8 evaluation, with fake transport."""
from copy import deepcopy
import hashlib
import io
import json

import pytest

from edara.agent.campaign_budget import CampaignLedger
from edara.agent.decisions import MODEL, SERVICE, UTF8_ENCODING, LEGACY_ENCODING, request_bytes, token_bound
from edara.agent.store_v2 import StateStoreError, digest
from edara.llm.client import LLMClient
from evaluation import checkpoint_view as cv, checkpoint_runner as cr, direction_checkpoint as cp
from evaluation.passage_pilot import PilotCalls
from test_direction_checkpoint import setup as old_setup
from test_agent_decisions import answer


@pytest.fixture(autouse=True)
def no_unmocked_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError('Checkpoint v2 attempted an unmocked network call.')
    monkeypatch.setattr(LLMClient, '_open_live', deny)


def setup(tmp_path, monkeypatch):
    config, old, view, chat_model = old_setup(tmp_path, monkeypatch)
    state = deepcopy(old['model_state'])
    row = state['candidates']['c1']
    row['hypothesis'] = dict(mechanism='A generic mechanism', assumptions=['May fail'],
        rival_explanation='A rival remains plausible', unknowns=['Uncertain effect'],
        falsification_rule='A contradictory observation rejects the claim')
    row['evidence'] = dict(evidence=[dict(statement='A bounded result', counterevidence='A contrary result')],
                           limitations=['Small sample'], open_questions=['Unresolved transfer'])
    row['experiment'] = dict(research_question='Compare the declared mechanisms',
        failure_interpretation='No demonstrated benefit', inconclusive_interpretation='Insufficient precision',
        assets=[dict(text='Detailed complete material')], procedures=['A complete execution procedure'])
    row['preflight'] = dict(issues=['Analysis support remains unresolved'], unique_request_count=10)
    body = dict(schema_version=cv.SNAPSHOT_SCHEMA, source_state_ref=old['source_state_ref'],
        checkpoint_kind='design_review', provenance=old['provenance'], sources={},
        scientific_state=state, exclusion='No Policy selection or future result')
    point = dict(body, checkpoint_id=digest(body))
    monkeypatch.setattr(cv, 'capture', lambda *args, **kwargs: point)
    return config, point, view, chat_model


def changed(point, mutate):
    body = deepcopy({k: v for k, v in point.items() if k != 'checkpoint_id'})
    mutate(body)
    return dict(body, checkpoint_id=digest(body))


def fake_transport(monkeypatch, chat_model, *, outcome='valid', blind_confidence=.8):
    sent = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, raw):
            super().__init__(raw)
            self.headers = {'Content-Length': str(len(raw))}
    def send(self, request, url, trace):
        payload = json.loads(request.data)
        sent.append((payload, request.data))
        assert 'SECRET_POLICY_CHOICE' not in json.dumps(payload)
        trace.begin(); trace.finish('success'); trace.before_write()
        if outcome == 'unknown':
            raise TimeoutError('Retain this unknown dispatched request')
        if payload['model'] == MODEL:
            result = answer(payload)
        else:
            body = json.loads(payload['messages'][-1]['content'])
            content = dict(items=[dict(question_id=k, score=2, confidence=blind_confidence,
                rationale='Conditional on the displayed material') for k in body['questions']])
            if outcome == 'invalid_blind':
                content = {'items': []}
            result = dict(model=chat_model, choices=[dict(finish_reason='stop', message=dict(content=json.dumps(content)))],
                          usage=dict(prompt_tokens=100, completion_tokens=100, total_tokens=200))
        return Response(json.dumps(result).encode())
    monkeypatch.setattr(LLMClient, '_open_live', send)
    return sent


def test_representation_is_lossless_and_historical_counter_unchanged():
    payload = dict(text='风险与反证 “完整”\n引用 \\ " α 😀', values=[True, 1, 1.0, None])
    legacy = json.dumps(payload, ensure_ascii=True).encode('utf-8')
    assert request_bytes(payload) == legacy
    assert token_bound(payload) == len(legacy) + 1024
    wire = request_bytes(payload, encoding=UTF8_ENCODING)
    assert json.loads(wire) == payload and wire != legacy
    assert request_bytes(dict(reversed(list(payload.items()))), encoding=UTF8_ENCODING) == wire
    assert token_bound(payload, encoding=UTF8_ENCODING) == len(wire) + 1024
    with pytest.raises(StateStoreError):
        request_bytes(payload, encoding='unversioned')


def test_dimension_material_coverage_and_shared_evidence(tmp_path, monkeypatch):
    _, point, _, _ = setup(tmp_path, monkeypatch)
    def second(body):
        body['provenance']['c2'] = {'candidate_sha256': 'b'*64}
        body['scientific_state']['candidates']['c2'] = deepcopy(body['scientific_state']['candidates']['c1'])
        body['scientific_state']['candidates']['c2']['hypothesis']['mechanism'] = 'A different mechanism'
    point = changed(point, second)
    result = cv.prepare(point)
    assert len(result['batches']) == 1
    state = result['batches'][0]['payload']['state']
    assert len(state['evidence_sources']) == 1
    assert state['candidates']['c1']['evidence_ref'] == state['candidates']['c2']['evidence_ref']
    for unit in result['units']:
        row = unit['model_state']['candidates'][unit['candidate_id']]
        assert row['hypothesis']['rival_explanation'] == 'A rival remains plausible'
        evidence = unit['model_state']['evidence_sources'][row['evidence_ref']]
        assert evidence['limitations'] == ['Small sample'] and evidence['open_questions']
        assert ('assets' in row['experiment']) == (unit['dimension'] == 'feasibility')
        assert row['experiment']['failure_interpretation'] == 'No demonstrated benefit'
    forged = deepcopy(result)
    forged['units'][0]['coverage'] = []
    forged['view_id'] = digest({k: v for k, v in forged.items() if k != 'view_id'})
    with pytest.raises(StateStoreError, match='required checkpoint material'):
        cv.validate_view(point, forged)


def test_missing_material_and_indivisible_capacity_are_distinct(tmp_path, monkeypatch):
    _, point, _, _ = setup(tmp_path, monkeypatch)
    def missing(body):
        row = body['scientific_state']['candidates']['c1']
        row.pop('method'); row.pop('preflight')
        row['evidence']['evidence'] = []
    absent = cv.prepare(changed(point, missing))
    by_dimension = {u['dimension']: u for u in absent['units']}
    assert by_dimension['feasibility']['status'] == 'missing_material'
    assert by_dimension['evidence_support']['missing'] == ['active_evidence']
    assert by_dimension['uncertainty_reduction']['status'] == 'ready'
    oversized = changed(point, lambda body: body['scientific_state']['candidates']['c1']['hypothesis'].update(
        rival_explanation='完整反证/complete counterevidence ' * 2000))
    result = cv.prepare(oversized)
    assert not result['batches']
    assert {u['status'] for u in result['units']} == {'input_capacity_exceeded'}
    assert all('完整反证' in u['model_state']['candidates']['c1']['hypothesis']['rival_explanation'] for u in result['units'])
    with pytest.raises(StateStoreError):
        cv.prepare(point, input_limit=24001)


@pytest.mark.parametrize('outcome', ['valid', 'unknown', 'invalid_blind'])
def test_native_utf8_both_evaluators_and_recovery(tmp_path, monkeypatch, outcome):
    config, point, source, model = setup(tmp_path, monkeypatch)
    point = changed(point, lambda body: body['scientific_state']['candidates']['c1']['hypothesis'].update(
        mechanism='保留科学材料及反证'))
    monkeypatch.setattr(cv, 'capture', lambda *args, **kwargs: point)
    sent = fake_transport(monkeypatch, model, outcome=outcome, blind_confidence=.3)
    root = tmp_path/'pilot'
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs = dict(source_view=source, root=root, config=config, ledger=ledger, policy_choice='SECRET_POLICY_CHOICE')
        first = cp.run_checkpoint_v2(point, **kwargs)
        after = ledger.receipt()['totals']
        reloaded = json.loads(json.dumps(point, sort_keys=True))
        second = cp.run_checkpoint_v2(reloaded, **kwargs)
        assert ledger.receipt()['totals'] == after
        assert len(sent) == (1 if outcome == 'unknown' else 2)
        if outcome == 'valid':
            assert first == second and len(first['evaluations']) == 4
            assert {r['status'] for r in first['evaluations']} == {'low_confidence'}
            native, wire = sent[0]
            blind = json.loads(sent[1][0]['messages'][-1]['content'])
            assert blind == dict(state=native['state'], questions=native['questions'])
            assert wire == request_bytes(native, encoding=UTF8_ENCODING)
            request = json.loads(next((root/'calls').glob('*-jev/request.json')).read_bytes())
            assert request['wire_sha256'] == hashlib.sha256(wire).hexdigest()
            assert request['measured_input_token_upper_bound'] == len(wire) + 1024
        else:
            assert first['status'] == second['status'] == 'no_valid_response'
        forged = changed(point, lambda body: body['scientific_state'].update(future_result='leaked'))
        with pytest.raises(StateStoreError, match='contemporary sources'):
            cp.run_checkpoint_v2(forged, **kwargs)
        assert ledger.receipt()['totals'] == after


def test_encoding_version_cannot_rebind_saved_response(tmp_path, monkeypatch):
    config, point, _, model = setup(tmp_path, monkeypatch)
    native = cv.prepare(point)['batches'][0]['payload']
    sent = fake_transport(monkeypatch, model)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        name = cp.PREFIX+'encoding-test'
        old = PilotCalls(tmp_path/'pilot', config, ledger)
        old.call(name, config['decision_services'][SERVICE], native=native)
        upgraded = PilotCalls(tmp_path/'pilot', config, ledger, native_encoding=UTF8_ENCODING)
        with pytest.raises(StateStoreError, match='cannot change'):
            upgraded.call(name, config['decision_services'][SERVICE], native=native)
        assert len(sent) == 1
        assert 'encoding' not in json.loads((tmp_path/'pilot/calls'/name/'request.json').read_bytes())


def test_prior_local_comparison_and_pilot_limits_survive_restart(tmp_path, monkeypatch):
    from budget_fixture import BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
    config, point, source, model = setup(tmp_path, monkeypatch)
    with CampaignLedger(config['campaign'], scope_id='local-comparison') as historical:
        historical.bind_request('historical-passage-call', 'a'*64)
        reservation = historical.reserve(base_url=CHAT_URL, model=CHAT_MODEL,
                                          input_token_upper_bound=194234, output_token_limit=1)
        historical.retain_uncertain(reservation, 'Historical fixture cost retained')
    sent = fake_transport(monkeypatch, model)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        assert cr._local_spent(ledger) == 194236 and ledger.pilot_spent() == 0
        report = cp.run_checkpoint_v2(point, source_view=source, root=tmp_path/'pilot', config=config, ledger=ledger)
        spent = ledger.pilot_spent()
        assert report['budget']['local_comparison_spent_microusd'] == 194236
        assert cr._local_spent(ledger) == 194236 + spent
    monkeypatch.setattr(cp, 'PILOT_LIMIT_MICROUSD', spent)
    # The persisted pilot authorization cannot be silently changed, even by a
    # new implementation or process. Restore the authorized ceiling to reopen.
    with pytest.raises(StateStoreError, match='cannot change'):
        cp.CheckpointLedger(config['campaign'])
    monkeypatch.setattr(cp, 'PILOT_LIMIT_MICROUSD', 100000)
    with cp.CheckpointLedger(config['campaign']) as ledger:
        assert ledger.pilot_spent() == spent
        monkeypatch.setattr(cp, 'PILOT_LIMIT_MICROUSD', spent)
        other = changed(point, lambda body: body['scientific_state'].update(question='Another complete question'))
        monkeypatch.setattr(cv, 'capture', lambda *args, **kwargs: other)
        report = cp.run_checkpoint_v2(other, source_view=source, root=tmp_path/'another', config=config, ledger=ledger)
        assert report['status'] == 'budget_insufficient'
        assert report['budget']['reasons'] == ['checkpoint_pilot_limit'] and len(sent) == 2


def test_whole_dimension_question_batches_are_complete(tmp_path, monkeypatch):
    config, point, _, _ = setup(tmp_path, monkeypatch)
    result = cv.prepare(point, max_questions=1)
    assert len(result['batches']) == 4
    assert [key for batch in result['batches'] for key in batch['question_ids']] == [u['question_id'] for u in result['units']]
    assert all(len(batch['payload']['questions']) == 1 for batch in result['batches'])
    assert all('rival_explanation' in batch['payload']['state']['candidates']['c1']['hypothesis'] for batch in result['batches'])
    config['decision_services'][SERVICE]['max_questions'] = 1
    assert len(cr.preview(point, config=config, policy=__import__('budget_fixture')._policy() | {
        'pricing': __import__('budget_fixture')._policy()['pricing'] + [dict(
            base_url=config['decision_services'][SERVICE]['base_url'], model=MODEL,
            response_model_aliases=config['decision_services'][SERVICE]['response_models'],
            input_microusd_per_million_tokens=42000, output_microusd_per_million_tokens=0,
            source_checked_on='2026-09-29', source_url='https://openrouter.ai/typesafe/jev-1.13')]
    })['calls']) == 8


def test_three_checkpoint_count_is_shared_with_v1(tmp_path, monkeypatch):
    config, point, source, model = setup(tmp_path, monkeypatch)
    sent = fake_transport(monkeypatch, model)
    old = cp.capture(source, checkpoint_kind='candidate_selection', candidates=[])
    with cp.CheckpointLedger(config['campaign']) as ledger:
        cp.run_checkpoint(old, source_view=source, root=tmp_path/'old', config=config, ledger=ledger)
    for index in range(3):
        current = changed(point, lambda body: body['scientific_state'].update(question='Question '+str(index)))
        monkeypatch.setattr(cv, 'capture', lambda *args, value=current, **kwargs: value)
        with cp.CheckpointLedger(config['campaign']) as ledger:
            kwargs = dict(source_view=source, root=tmp_path/('v2-'+str(index)), config=config, ledger=ledger)
            if index < 2:
                assert cp.run_checkpoint_v2(current, **kwargs)['status'] == 'completed'
            else:
                with pytest.raises(StateStoreError, match='three real checkpoints'):
                    cp.run_checkpoint_v2(current, **kwargs)
    assert len(sent) == 6


def test_preflight_requires_a_saved_contemporary_request(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.store_v2 import ObjectRef
    import edara.agent.output_context as output
    objects = {}
    calls = []
    expected = dict(schema_version='edara.experiment-preflight/v1', experiment_sha256='e'*64,
                    issues=[dict(kind='analysis_capability_gap', reason='Unavailable then')])
    for seq, preflight in [(2, expected), (1, dict(expected, issues=[])),
                           (3, dict(expected, experiment_sha256='f'*64))]:
        request_ref = ObjectRef('fixture', 'model_request', 'edara.agent-model-request/v1', str(seq)*64, 1)
        request = dict(messages=[dict(content='execution_preflight')], original=dict(inputs=dict(execution_preflight=preflight)))
        objects[request_ref.sha256] = request
        objects[str(seq)] = dict(request_ref=request_ref.as_dict(), prepared_state_ref=dict(sequence=seq))
        calls.append((str(seq), str(seq)))
    view = SimpleNamespace(references=lambda _: calls, read_object=lambda ref: objects[ref.sha256 if isinstance(ref,ObjectRef) else ref])
    monkeypatch.setattr(output, 'scientific_prompt', lambda view, request: json.dumps(request['original']))
    saved = cv.retained_preflight(view, 'e'*64)
    assert saved['value'] == expected and saved['reference']['sha256'] == '2'*64
    assert cv.retained_preflight(view, '9'*64) is None


def test_saved_jev_settles_before_budget_for_remaining_blind_call(tmp_path, monkeypatch):
    from budget_fixture import BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
    from edara.agent.model_transport import JournalModelTransport
    config, point, source, model = setup(tmp_path, monkeypatch)
    sent = fake_transport(monkeypatch, model)
    original = JournalModelTransport._settle
    interrupts = []
    def interrupt_once(self, *args):
        if not interrupts:
            interrupts.append(True)
            raise InterruptedError('Provider bytes saved before accounting settlement')
        return original(self, *args)
    monkeypatch.setattr(JournalModelTransport, '_settle', interrupt_once)
    root = tmp_path/'pilot'
    with cp.CheckpointLedger(config['campaign']) as ledger:
        kwargs = dict(source_view=source, root=root, config=config, ledger=ledger)
        first = cp.run_checkpoint_v2(point, **kwargs)
        assert first['status'] == 'no_valid_response' and len(sent) == 1
        prepared = cr.preview(point, config=config, policy=ledger.receipt()['policy'])
        blind_cost = prepared['calls'][1]['cost_microusd']
        other_cost = 100000 - ledger.pilot_spent() - (blind_cost - 500)
        ledger.bind_request(cp.PREFIX+'another-shadow-call', 'c'*64)
        reserved = ledger.reserve(base_url=CHAT_URL, model=CHAT_MODEL,
            input_token_upper_bound=other_cost-2, output_token_limit=1)
        ledger.retain_uncertain(reserved, 'Another checkpoint consumed campaign headroom')
        assert cr._budget(ledger, prepared['calls'], root)['reasons'] == ['checkpoint_pilot_limit']
    with cp.CheckpointLedger(config['campaign']) as ledger:
        second = cp.run_checkpoint_v2(point, source_view=source, root=root, config=config, ledger=ledger)
        assert second['status'] == 'completed' and not second['budget']['reasons']
        assert len(sent) == 2 and ledger.receipt()['totals']['attempted_calls'] == 3


def test_replay_only_transport_cannot_start_a_request(tmp_path, monkeypatch):
    config, point, _, _ = setup(tmp_path, monkeypatch)
    native = cv.prepare(point)['batches'][0]['payload']
    with cp.CheckpointLedger(config['campaign']) as ledger:
        calls = PilotCalls(tmp_path/'pilot', config, ledger, native_encoding=UTF8_ENCODING, replay_only=True)
        with pytest.raises(StateStoreError, match='cannot dispatch'):
            calls.call(cp.PREFIX+'missing-saved-response', config['decision_services'][SERVICE], native=native)
        assert ledger.receipt()['totals']['attempted_calls'] == 0

