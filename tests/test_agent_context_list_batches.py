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
            statement_sha256=p['statement']['statement_sha256'], relation=p['expected_relation'],
            status='accepted', source_entailment=True, relation_entailment=True, scope_consistent=True,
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
            assert not pending and len(completed) == 2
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
