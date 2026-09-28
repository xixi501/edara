"""List management uses real Policy, captured calls and scientific reduction."""
import base64
import json
import pytest

import control_fixture as f
from test_agent_research_context import create
from test_agent_review_context import prepare_review, attach, accepted
from edara.agent.context_management import pending_plans
from edara.agent.context_list_batches import records, frontier
from edara.agent.execution_state import read_skill_executions
from edara.agent.store_v2 import canonical_bytes


def capacity_plan(count=93, *, shared_size=12000, item_size=900):
    """Fixed scientific workload; no live run, model or source is needed."""
    pairs = [dict(target_atom=dict(atom_id=f'atom-{i // 3}',
                                  condition=f'Only cohort {i // 3}: ' + 'condition ' * (item_size // 10)),
                  statement=dict(statement_sha256=f'{i + 1:064x}',
                                 qualifiers=['No causal interpretation.'], exact_quote=f'Observed result {i}.'),
                  requested_need='direct_validation', expected_relation='supports') for i in range(count)]
    return dict(implementation='context-manager/v3', cause='input_capacity', call_id=None,
        capability_id='evidence.relation.review', role='scientific_reviewer',
        prompt=json.dumps(dict(instructions='Review every supplied pair without changing its conditions.',
            pairs=pairs, evidence_plan=dict(needs=[dict(atom_id=f'atom-{i}', need='direct_validation')
                                                 for i in range((count + 2) // 3)],
                                          shared_constraint='Keep all uncertainty. ' + 'x' * shared_size))),
        system='Classify scientific evidence.', snapshot=None,
        operation_id='invocation:model:scientific_reviewer:0', state_ref={'sequence': 1},
        source_hashes=[], batch_target=6000,
        budget=dict(input_limit=120000, output_reserve=32768,
                    model_identity={'adapter_id': 'synthetic-reviewer', 'provider_endpoint_id': 'fixture',
                                    'model_id': 'fixture-reviewer'},
                    tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'}))


def capacity_view(monkeypatch, plan):
    from types import SimpleNamespace
    from edara.agent import context_management as management
    from edara.agent import task_state
    from edara.agent.store_v2 import StateRef
    ref = SimpleNamespace(sha256='a' * 64)
    view = SimpleNamespace(state_ref=StateRef('fixture', 1, 'b' * 64), rows=[])
    view.references = lambda collection: [(ref.sha256, ref)] if collection == 'context_plans' else []
    view.read_object = lambda _ref: plan
    view.reference = lambda _collection, _key: None
    monkeypatch.setattr(task_state, 'read_task_root', lambda _view: {'task_id': 'synthetic-task'})
    monkeypatch.setattr(management, 'management_results', lambda current, _ref: current.rows)
    return view, ref


def test_v3_relation_workload_preserves_all_93_pairs_and_resume_frontier(monkeypatch):
    from copy import deepcopy
    from edara.agent import context_list_batches as batches, context_list_work as work
    from edara.agent import context_management as management
    from edara.agent.context_management import management_routes
    from edara.agent.research_memory import context_query
    plan = capacity_plan()
    original = deepcopy(plan)
    view, ref = capacity_view(monkeypatch, plan)
    required_sources = [dict(source_ref={'sha256': 'c' * 64}, text_field='/source_text',
                             start=0, end=23, text='Preserve the full goal.')]
    monkeypatch.setattr(management, 'document', lambda _plan: {'required_sources': required_sources})
    expected = work.work(plan)['work_ids']
    source_body = json.loads(plan['prompt'])
    observed = []
    restored = False
    for _ in range(200):
        next_item = batches.next_work(view, ref, plan)
        if next_item is None:
            break
        interval, _, _ = next_item
        actions = management_routes(view, ref, plan)
        assert actions in {('context.split',), ('context.continue_batch',)}
        row = dict(sequence=len(view.rows), partition=list(interval), call_id=None,
                   work_ids=expected[interval[0]:interval[1]], mode='list_split', feedback=None)
        if actions == ('context.split',):
            row.update(batch_status='split', children=[list(child) for child in work.split(plan, *interval)])
        else:
            captured = batches.request_context(view, ref, plan, actions[0])
            body = json.loads(context_query(captured))
            assert captured['token_count'] <= plan['budget']['input_limit']
            assert work.workload_size(plan, *interval) <= plan['batch_target']
            assert body['evidence_plan'] == source_body['evidence_plan']
            assert body['instructions'] == source_body['instructions']
            assert body['required_sources'] == required_sources
            assert body['pairs'] == source_body['pairs'][interval[0]:interval[1]]
            payload = dict(relations=[dict(target_atom_id=p['target_atom']['atom_id'],
                statement_sha256=p['statement']['statement_sha256'], requested_need=p['requested_need'],
                relation='insufficient', status='insufficient', quote_location_accurate=True,
                proposition_supported=False, condition_mechanism_sufficient=False,
                cross_sentence_complete=True, reason_code='synthetic_uncertainty') for p in body['pairs']])
            work.validate_payload(plan, *interval, payload)
            work.validate_fields(plan, *interval, payload)
            observed.extend(row['work_ids'])
            row.update(mode='list_continue', batch_status='completed', children=[], call_id=f'call-{len(view.rows)}')
        view.rows.append(row)
        if len(observed) >= 20 and not restored:
            before = batches.frontier(view, ref, plan)
            view.rows = json.loads(json.dumps(view.rows))
            assert batches.frontier(view, ref, plan) == before
            restored = True
    else:
        pytest.fail('Frozen list work did not terminate.')
    assert restored and observed == expected and len(set(observed)) == 93
    assert not batches.frontier(view, ref, plan)[0]
    assert management_routes(view, ref, plan) == ()
    assert plan == original


def test_v3_small_and_indivisible_work_use_soft_target_and_hard_limit(monkeypatch):
    from edara.agent import context_list_batches as batches, context_list_work as work
    from edara.agent.context_management import management_routes
    plan = capacity_plan(2, item_size=20)
    view, ref = capacity_view(monkeypatch, plan)
    assert management_routes(view, ref, plan) == ('context.continue_batch',)
    # Shared material exceeds the soft workload target and must stay present.
    assert batches.request_context(view, ref, plan, 'context.continue_batch')['token_count'] > 6000
    plan.update(capacity_plan(1, item_size=8000))
    assert work.workload_size(plan, 0, 1) > 6000
    assert management_routes(view, ref, plan) == ('context.continue_batch',)
    plan['budget']['input_limit'] = 1000
    assert management_routes(view, ref, plan) == ()


def test_v3_hard_limit_requires_split_and_preserves_invalid_feedback(monkeypatch):
    from edara.agent import context_list_batches as batches
    from edara.agent.context_management import management_routes
    plan = capacity_plan(2, shared_size=100, item_size=100)
    view, ref = capacity_view(monkeypatch, plan)
    full = batches.request_context(view, ref, plan, 'context.continue_batch')['token_count']
    plan['budget']['input_limit'] = 1
    assert management_routes(view, ref, plan) == ('context.split',)
    plan['budget']['input_limit'] = full + 100
    view.rows = [dict(sequence=0, partition=[0, 2], mode='list_continue', batch_status='invalid',
        children=[], call_id='failed-call', feedback=dict(field='relations',
            accepted={'0': {'preserved_scientific_verdict': 'x' * 2000}}, errors={'1': 'Invalid assessment.'}))]
    # Parent feedback may not be discarded by creating new child partitions.
    assert management_routes(view, ref, plan) == ()


def test_v3_truncation_forces_split_and_singleton_retries_are_bounded(monkeypatch):
    from edara.agent.context_management import management_routes
    plan = capacity_plan(2, item_size=20)
    plan.update(cause='output_truncated', call_id='original-truncated')
    view, ref = capacity_view(monkeypatch, plan)
    assert management_routes(view, ref, plan) == ('context.split',)
    plan.update(capacity_plan(1, item_size=20), cause='output_truncated', call_id='original-truncated')
    # Preserve the existing transaction that consumes the original response.
    assert management_routes(view, ref, plan) == ('context.output_compact',)
    for attempt in range(1, 4):
        view.rows.append(dict(sequence=attempt, partition=[0, 1], mode='list_continue',
            batch_status='truncated', children=[], call_id=f'truncated-{attempt}', feedback=None))
        expected = ('context.list_compact',) if attempt < 3 else ()
        assert management_routes(view, ref, plan) == expected


def test_v2_routes_keep_historical_summary_and_large_batch_choices(monkeypatch):
    from edara.agent import context_management as management, context_summary_reuse
    plan = capacity_plan(93)
    plan['implementation'] = 'context-manager/v2'
    view, ref = capacity_view(monkeypatch, plan)
    monkeypatch.setattr(management, 'pieces', lambda _plan: [{'source': 'frozen-topic'}])
    monkeypatch.setattr(context_summary_reuse, 'reusable_summary', lambda *_args: None)
    assert management.management_routes(view, ref, plan) == ('context.split', 'context.summarize')
    view.rows = [dict(sequence=0, partition=[0, 93], mode='list_split', batch_status='split',
                     children=[[0, 46], [46, 93]], call_id=None, feedback=None)]
    assert management.management_routes(view, ref, plan) == ('context.split', 'context.continue_batch')
    plan['implementation'] = 'context-manager/v3'
    assert management.management_routes(view, ref, plan) == ('context.split',)


def test_large_screen_list_has_deterministic_first_call_capacity_bound():
    from edara.agent.context_list_work import output_token_upper_bound, split
    candidates = [{'candidate_id': f'candidate-{i}'} for i in range(76)]
    plan = {
        'capability_id': 'literature.screen',
        'prompt': json.dumps({'instructions': 'screen', 'candidates': candidates}),
        'operation_id': 'screen', 'state_ref': '0' * 64,
        'source_hashes': [], 'implementation': 'context-manager/v2',
        'budget': {'output_reserve': 32768},
    }
    assert output_token_upper_bound(plan, 0, 76) > plan['budget']['output_reserve']
    assert split(plan, 0, 76) == ((0, 38), (38, 76))
    assert output_token_upper_bound(plan, 0, 12) <= plan['budget']['output_reserve']


def test_list_request_ignores_resolved_parent_with_same_operation_prefix(monkeypatch):
    """A compacted invocation may retain a resolved predecessor plan."""
    import edara.agent.context_list_batches as batches

    class Ref:
        def __init__(self, sha256):
            self.sha256 = sha256

    old_ref, current_ref = Ref('old-plan'), Ref('current-plan')
    old_plan = {'operation_id': 'invocation', 'call_id': 'old-call'}
    current_plan = {'operation_id': 'invocation', 'call_id': 'current-call'}
    turn = {'selected_action': {'action_type': 'context_management',
                                'capability_id': 'context.continue_batch'}}

    class View:
        def references(self, collection):
            if collection == 'context_plans':
                return [('old', old_ref), ('current', current_ref)]
            if collection == 'turn_decisions':
                return [('turn', Ref('turn-ref'))]
            return []

        def read_object(self, ref):
            if ref is old_ref:
                return old_plan
            if ref is current_ref:
                return current_plan
            return turn

        def reference(self, collection, key):
            if collection == 'context_resolutions' and key == old_ref.sha256:
                return Ref('resolved')
            if collection == 'context_resolutions':
                return None
            if collection == 'turn_outcomes':
                return None
            return None

    expected_operation = 'invocation:list:batch:0'
    expected_context = {'messages': ['frozen']}
    monkeypatch.setattr(batches, 'next_work', lambda view, ref, plan: ((0, 1), 0, None))
    monkeypatch.setattr(batches, 'routes', lambda view, ref, plan: ('context.continue_batch',))
    monkeypatch.setattr(batches, 'operation', lambda plan, interval, attempt: expected_operation)
    monkeypatch.setattr(batches, 'request_context', lambda view, ref, plan, route: expected_context)
    request = {'operation_id': expected_operation}
    assert batches.validate_request(View(), request, expected_context) is True


def choose_batch(view, default):
    actions = view['legal_actions']
    management = [a for a in actions if a['action_type'] == 'context_management']
    if management:
        for capability in ('context.continue_batch', 'context.list_compact', 'context.split'):
            selected = next((a for a in management if a['capability_id'] == capability), None)
            if selected:
                return selected
    return default


def truncate_first(transport, monkeypatch):
    save = transport.journal.save_response
    def truncated(call_id, raw, *, usage):
        if transport.sends == 0:
            envelope = json.loads(raw)
            body = json.loads(base64.b64decode(envelope['provider_response_base64']))
            body['choices'][0]['finish_reason'] = 'length'
            envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(body)).decode()
            raw = canonical_bytes(envelope)
        return save(call_id, raw, usage=usage)
    monkeypatch.setattr(transport.journal, 'save_response', truncated)


def test_policy_splits_truncated_review_and_reduces_real_receipts(tmp_path, monkeypatch):
    with create(tmp_path/'run') as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, model = attach(store, loop, context, [accepted] * 12)
        truncate_first(transport, monkeypatch)
        policy.transport.choose_action = choose_batch
        try:
            loop.execute_pending(created_at=f.NOW)
            _, ref, plan = pending_plans(store.view())[0]
            assert transport.sends == 1
            for _ in range(12):
                outcome = loop.step(created_at=f.NOW, policy_model=policy)
                assert outcome['status'] == 'running', outcome
                if not pending_plans(store.view()):
                    break
            pending, completed = frontier(store.view(), ref, plan)
            assert not pending and len(completed) == 2
            assert transport.sends == 3
            assert all(row['batch_status'] == 'completed' for row in completed)
            loop.step(created_at=f.NOW, policy_model=policy)
            reviews = [row for row in read_skill_executions(store.view())
                       if row['skill_invocation']['capability_id'] == 'literature.atom.review']
            assert len(reviews) == 1 and reviews[0]['skill_result']['status'] == 'completed'
            assert reviews[0]['skill_result']['usage']['model_calls'] == 2
            assert transport.sends == 3
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()


def test_invalid_batch_repairs_only_its_items(tmp_path, monkeypatch):
    def invalid(prompt):
        payload = json.loads(accepted(prompt))
        payload['items'][-1]['verdict'] = 'not_a_verdict'
        return json.dumps(payload)
    def repair(prompt):
        body = json.loads(prompt)
        assert body['batch_correction']['errors']
        assert body['batch_correction']['field'] == 'items'
        return accepted(prompt)
    with create(tmp_path/'run') as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, _ = attach(store, loop, context, [accepted, invalid, repair, accepted])
        truncate_first(transport, monkeypatch)
        policy.transport.choose_action = choose_batch
        try:
            loop.execute_pending(created_at=f.NOW)
            _, ref, plan = pending_plans(store.view())[0]
            for _ in range(8):
                outcome = loop.step(created_at=f.NOW, policy_model=policy)
                assert outcome['status'] == 'running', outcome
                if not pending_plans(store.view()):
                    break
            rows = records(store.view(), ref)
            assert [r['batch_status'] for r in rows] == ['split', 'invalid', 'completed', 'completed']
            assert rows[1]['batch_id'] == rows[2]['batch_id'] != rows[3]['batch_id']
            assert not store.view().references('output_feedback')
            loop.step(created_at=f.NOW, policy_model=policy)
            assert transport.sends == 4
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()


@pytest.mark.parametrize('capability,duplicate_assignment', [
    ('literature.atom.extract', False), ('evidence.statement.extract', False),
    ('evidence.relation.review', False), ('literature.atom.extract', True),
])
def test_native_list_ports_reduce_each_real_batch(tmp_path, monkeypatch, capability, duplicate_assignment):
    import api_research_fixture as fixture
    import research_fixture
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer, GLMEvidenceReviewer
    from edara.agent.turn_state import pending_turn
    from test_agent_output_feedback import Transport, PARAMETERS
    from edara.agent.model_transport import NativeResearchJSONModel
    from edara.agent.model_budget_state import read_model_authorization

    original_plan = research_fixture.FakeAtomProposer.plan_atoms
    def two_atoms(self, **kwargs):
        rows, receipt, usage = original_plan(self, **kwargs)
        for row in rows:
            row['max_atoms'] = 2
        if duplicate_assignment:
            rows.insert(1, dict(rows[0], roles=['evaluation_protocol']))
        return rows, receipt, usage
    monkeypatch.setattr(research_fixture.FakeAtomProposer, 'plan_atoms', two_atoms)

    observed = dict(truncate=False, truncated=False, corrected=False)
    def response(prompt):
        body = json.loads(prompt)
        if 'source_clauses' in body:
            if duplicate_assignment and body['previous_atoms'] and not observed['truncated']:
                observed.update(truncate=True, truncated=True)
            if body.get('batch_correction'):
                assert duplicate_assignment
                assert any('earlier assignment' in e for e in body['batch_correction']['errors'].values())
                observed['corrected'] = True
                # No distinct assertion remains in this source passage.
                return json.dumps(dict(atoms=[]))
            rows = []
            limit = 1 if duplicate_assignment and not body['previous_atoms'] else body['max_atoms']
            for source in body['source_clauses'][:limit]:
                clause = source['source_clauses'][0]
                atom = research_fixture.FakeAtomProposer().extract_atoms(candidate={}, roles=body['roles'],
                    chunks=[dict(chunk_id=source['chunk_id'], text=clause)], max_atoms=1)[0].rows[0]
                atom.pop('source_clause')
                atom.pop('mechanism')
                atom.update(source_clause_index=0, condition='Under the conditions of the supplied source',
                            expected_effect=clause)
                rows.append(atom)
            return json.dumps(dict(atoms=rows))
        if 'chunks' in body:
            return json.dumps(dict(statements=[dict(source_index=c['source_index'], statement=c['text'],
                qualifiers=['synthetic source']) for c in body['chunks']]))
        return json.dumps(dict(relations=[dict(target_atom_id=p['target_atom']['atom_id'],
            statement_sha256=p['statement']['statement_sha256'], requested_need=p['requested_need'],
            relation=p['expected_relation'], status='accepted', quote_location_accurate=True,
            proposition_supported=True, condition_mechanism_sufficient=True,
            cross_sentence_complete=True,
            reason_code='synthetic_assessment') for p in body['pairs']]))

    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, _, _ = fixture.setup(store, tmp_path/'unused', target='proposal-prefix',
            role_limits={'proposer': {'context_batch_target': 20000}})
        context = loop.research_context
        try:
            for _ in range(100):
                context.synchronize(store)
                turn = pending_turn(store.view()) or loop.select_next(created_at=f.NOW, policy_model=policy)
                if turn['selected_action']['capability_id'] == capability:
                    break
                assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
            else:
                pytest.fail('Policy did not reach the requested list capability.')
            role = 'scientific_reviewer' if capability.endswith('review') else 'proposer'
            identity = read_model_authorization(store.view())['roles'][role]['identity']
            transport = Transport(store, identity, [response] * 30)
            model = NativeResearchJSONModel(transport, role=role, context_factory=context, parameters=PARAMETERS)
            skill = loop.registry.resolve(capability)
            if role == 'proposer':
                skill.proposer = DeepSeekEvidenceProposer(model)
            else:
                skill.reviewer = GLMEvidenceReviewer(model)
            loop.model_ports = (model, *loop.model_ports)
            if duplicate_assignment:
                save = transport.journal.save_response
                def save_response(call_id, raw, *, usage):
                    if observed.pop('truncate', False):
                        envelope = json.loads(raw)
                        body = json.loads(base64.b64decode(envelope['provider_response_base64']))
                        body['choices'][0]['finish_reason'] = 'length'
                        envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(body)).decode()
                        raw = canonical_bytes(envelope)
                    return save(call_id, raw, usage=usage)
                monkeypatch.setattr(transport.journal, 'save_response', save_response)
            else:
                truncate_first(transport, monkeypatch)
            policy.transport.choose_action = choose_batch
            loop.execute_pending(created_at=f.NOW)
            _, ref, plan = pending_plans(store.view())[0]
            assert plan['capability_id'] == capability and transport.sends == (3 if duplicate_assignment else 1)
            for _ in range(12):
                outcome = loop.step(created_at=f.NOW, policy_model=policy)
                assert outcome['status'] == 'running', outcome
                if not pending_plans(store.view()):
                    break
            pending, completed = frontier(store.view(), ref, plan)
            from edara.agent.context_list_work import work
            work_ids = work(plan)['work_ids']
            expected_partitions = ([[0, 3], [3, 6], [6, 9], [9, 12]]
                if capability == 'evidence.relation.review' else
                [[0, len(work_ids) // 2], [len(work_ids) // 2, len(work_ids)]])
            assert not pending
            assert [row['partition'] for row in completed] == expected_partitions
            assert [identity for row in completed for identity in row['work_ids']] == work_ids
            assert len({row['call_id'] for row in completed}) == len(completed)
            if duplicate_assignment:
                assert observed['corrected'] and transport.sends == 6
                assert [r['batch_status'] for r in records(store.view(), ref)] == [
                    'split', 'invalid', 'completed', 'completed']
                assert not store.view().references('output_feedback')
            loop.step(created_at=f.NOW, policy_model=policy)
            executions = [r for r in read_skill_executions(store.view())
                          if r['skill_invocation']['capability_id'] == capability]
            assert len(executions) == 1 and executions[0]['skill_result']['status'] == 'completed'
            assert executions[0]['skill_result']['usage']['model_calls'] >= 2
            if capability == 'evidence.relation.review':
                assert executions[0]['skill_result']['usage']['model_calls'] == len(completed)
            assert all(store.view().get('model_calls', r['call_id'])['phase'] == 'committed' for r in completed)
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()


def test_persistent_truncation_stops_without_false_completion(tmp_path, monkeypatch):
    with create(tmp_path/'run') as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, _ = attach(store, loop, context, [accepted] * 20)
        save = transport.journal.save_response
        def truncate(call_id, raw, *, usage):
            envelope = json.loads(raw)
            response = json.loads(base64.b64decode(envelope['provider_response_base64']))
            response['choices'][0]['finish_reason'] = 'length'
            envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
            return save(call_id, canonical_bytes(envelope), usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', truncate)
        policy.transport.choose_action = choose_batch
        try:
            loop.execute_pending(created_at=f.NOW)
            _, ref, plan = pending_plans(store.view())[0]
            for _ in range(15):
                outcome = loop.step(created_at=f.NOW, policy_model=policy)
                if outcome['status'] != 'running':
                    break
            assert outcome['status'] == 'paused'
            assert frontier(store.view(), ref, plan)[0]
            assert not [r for r in read_skill_executions(store.view())
                        if r['skill_invocation']['capability_id'] == 'literature.atom.review']
            assert not store.view().references('output_feedback')
            assert transport.sends <= 7
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()


@pytest.mark.parametrize('stop_at', ['received', 'batch_committed', 'before_merge', 'after_merge'])
def test_list_resume_in_new_process_without_resending(tmp_path, monkeypatch, record_property, stop_at):
    import subprocess
    import sys
    import time
    from pathlib import Path
    root = tmp_path/'run'
    with create(root) as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, _ = attach(store, loop, context, [accepted] * 5)
        truncate_first(transport, monkeypatch)
        policy.transport.choose_action = choose_batch
        try:
            loop.execute_pending(created_at=f.NOW)
            loop.step(created_at=f.NOW, policy_model=policy)  # split, no model
            if stop_at == 'received':
                transport.interrupt = True
                with pytest.raises(InterruptedError):
                    loop.step(created_at=f.NOW, policy_model=policy)
            else:
                loop.step(created_at=f.NOW, policy_model=policy)
                if stop_at in {'before_merge', 'after_merge'}:
                    loop.step(created_at=f.NOW, policy_model=policy)
                if stop_at == 'after_merge':
                    loop.step(created_at=f.NOW, policy_model=policy)
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()
        # Index deletion cannot delete requests or the context work manifest.
        index = root/'indexes'/'research.sqlite3'
        if index.exists():
            index.unlink()
    worker = '''
import sys
sys.path.insert(0, sys.argv[1])
import control_fixture as f
from test_agent_research_context import create, spans
from test_agent_review_context import attach, accepted
from test_agent_context_list_batches import choose_batch
from edara.agent.context_management import pending_plans
from edara.agent.research_context import NativeResearchContext
from edara.agent.execution_state import read_skill_executions
from edara.agent.research_history import history_report
from edara.agent.store_v2 import ObjectRef
with create(sys.argv[2], reopen=True) as store:
    loop, policy, *_ = f.setup(store)
    context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
    loop.research_context = context
    policy.context_factory = context
    policy.transport.choose_action = choose_batch
    transport, _ = attach(store, loop, context, [accepted])
    before = {key: store.read_object(ref) for key, ref in store.view().references('model_calls')}
    def reviews():
        return [r for r in read_skill_executions(store.view()) if r['skill_invocation']['capability_id']=='literature.atom.review']
    for _ in range(6):
        if reviews(): break
        outcome = loop.step(created_at=f.NOW, policy_model=policy)
        assert outcome['status']=='running', outcome
    assert len(reviews())==1 and reviews()[0]['skill_result']['usage']['model_calls']==2
    assert transport.sends == (1 if sys.argv[3] in ('received','batch_committed') else 0)
    for key, previous in before.items():
        current = store.view().get('model_calls', key)
        assert current['response_ref']==previous['response_ref'] and current['usage']==previous['usage']
    history = history_report(store)['context_management'][0]
    assert history['resolved'] and not history['work_coverage']['remaining_work_ids']
    assert store.verify()['verdict']=='passed'
    context.close()
'''
    started = time.perf_counter()
    result = subprocess.run([sys.executable, '-c', worker, str(Path(__file__).parent), str(root), stop_at],
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    record_property('recovery_seconds', time.perf_counter() - started)
