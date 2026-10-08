from copy import deepcopy
import json

import pytest

from edara.agent.context_encoding import reference_body, expand_body, capsule_body
from edara.agent.research_context import request_token_upper_bound
from edara.agent.research_memory import (MemoryQuery, MemoryResult, build_context_budget,
    build_context_capsule, context_query, ContextBudgetExceeded)
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, canonical_bytes


def test_lossless_references_preserve_constraints_and_literal_reference_objects():
    quote = 'Negative result; only measured on development data. ' * 40
    body = {'claim': quote, 'review': {'counterevidence': quote},
            'literal': {'$ref': 0}, 'null': None, 'values': [1, True, quote]}
    encoded = reference_body(body)
    assert expand_body(encoded) == body
    assert len(canonical_bytes(encoded)) < len(canonical_bytes(body))
    assert body['claim'] == quote
    duplicate = deepcopy(encoded)
    duplicate['references'].append(duplicate['references'][0])
    with pytest.raises(StateStoreError, match='repeated'):
        expand_body(duplicate)
    forged = deepcopy(encoded)
    forged['references'][0][1] = len(forged['values'])
    with pytest.raises(StateStoreError, match='index'):
        expand_body(forged)


def test_large_proposal_uses_exact_references_with_capsule_v4():
    document = {'counterevidence': 'Negative evidence remains mandatory. ' * 200,
                'design': {'scope': 'Development-only observations. ' * 200}}
    document['review_history'] = [deepcopy(document) for _ in range(8)]
    prompt = json.dumps(document)
    query = MemoryQuery(StateRef('fixture', 1, 'a' * 64), 'proposer', 'scope', 'proposal')
    result = MemoryResult(query, 'b' * 64, (), 'lexical_baseline')
    capsule = build_context_capsule(result, instructions='Review the design.',
        model_identity={'model': 'fixture'}, count_tokens=request_token_upper_bound,
        tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
        token_limit=22000, request_token_limit=22000, request_prompt=prompt,
        compact_request=True, capture_sources=True)
    assert capsule['query_encoding'] == 'references'
    assert capsule_body(capsule)['query'] == document
    assert json.loads(context_query(capsule)) == document
    assert json.loads(context_query({'messages': capsule['messages']})) == document
    assert capsule['token_count'] <= 22000


def test_proposal_model_projection_is_not_rewritten_as_generic_excerpts(monkeypatch):
    from edara.agent import context_management
    text = 'Exact source statement. ' * 80
    document = {'query': {'inputs': {'evidence_view': {
        'schema_version': 'edara.proposal-model-input/v1',
        'evidence': [{'source_statement': text, 'source_quote': text}],
    }}}, 'required_sources': []}
    monkeypatch.setattr(context_management, 'document', lambda _plan: document)
    plan = {'capacity_diagnostic': None, 'capability_id': 'proposal.hypothesis.compose'}
    assert context_management.compressible_fields(plan) == []


@pytest.mark.parametrize('window,bound,expected', [(131072, 120000, 96256), (200000, 120000, 120000)])
def test_context_budget_reserves_output_before_assigning_input(window, bound, expected):
    budget = build_context_budget(role='proposer', model_identity={'model': 'fixture'},
        tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
        request_bound=bound, model_context_window=window,
        output_reserve=32768, safety_margin=2048)
    assert budget['input_limit'] == expected
    assert budget['input_limit'] > 6000
    assert budget['input_limit'] + budget['output_reserve'] + budget['safety_margin'] <= window


def test_empty_input_window_does_not_create_a_fake_budget():
    with pytest.raises(ContextBudgetExceeded):
        build_context_budget(role='proposer', model_identity={'model': 'fixture'},
            tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
            request_bound=1000, model_context_window=1024, output_reserve=1024)


def test_evidence_partitions_preserve_shared_constraints_and_indivisible_source_spans():
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    queries = []
    class Probe:
        def context_fits(self, *, system, prompt, batch_target=False):
            queries.append(json.loads(prompt))
            return request_token_upper_bound([dict(role='system', content=system),
                                              dict(role='user', content=prompt)]) <= 6500
    port = DeepSeekEvidenceProposer(Probe())
    plan = {'needs': [{'need': 'conflict_failure', 'search_hint': 'Check failure cases.'}]}
    atoms = {'atoms': [{'atom_id': 'atom-a', 'candidate_id': 'paper-a',
                        'technical_atom': {
                            'condition': 'Development data only; no causal inference.'
                        }}]}
    gap = {'description': 'The contradictory result must remain visible.'}
    chunks = [dict(chunk_id='chunk-' + str(i), text=('Source %d. ' % i) * size, char_start=i * 20000)
              for i, size in enumerate([350, 350, 900])]
    index = dict(candidate_id='source-one', chunks=chunks, chunk_count=len(chunks))
    before = deepcopy(index)
    groups = port.statement_batches(evidence_plan=plan, atom_set=atoms, chunk_indexes=[index], evidence_gap=gap)
    assert [group['chunk_count'] for group in groups] == [1, 1, 1]
    assert [chunk for group in groups for chunk in group['chunks']] == chunks
    assert index == before
    for group in groups:
        _, messages = port.statement_messages(evidence_plan=plan, atom_set=atoms,
            chunk_indexes=[group], evidence_gap=gap)
        body = json.loads(messages['prompt'])
        assert body['evidence_plan'] == plan
        assert body['target_atoms'] == [{'atom_id': 'atom-a', 'candidate_id': 'paper-a',
                                         'condition': 'Development data only; no causal inference.'}]
        assert body['evidence_gap'] == gap
    assert queries and all(q['evidence_gap'] == gap for q in queries)
    # An oversized single chunk remains whole for the normal management path.
    _, last = port.statement_messages(evidence_plan=plan, atom_set=atoms,
        chunk_indexes=groups[-1:], evidence_gap=gap)
    assert not port.model.context_fits(**last)


def test_capacity_partition_probe_survives_received_response_and_rebinding(tmp_path):
    import control_fixture as f
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    from edara.agent.research_contracts import build_research_scope

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, [json.dumps(SCOPE)])
        model = loop.model_ports[0]
        probe_states = []
        def context(view, **kwargs):
            # Later journal entries stand in for growing retrieval context.
            if probe_states and view.state_ref != probe_states[0]:
                raise ContextBudgetExceeded('Later context changes the partition.')
            probe_states.append(view.state_ref)
            return f.context_factory(view, **kwargs)
        model.context_factory = context
        def frame(topic):
            messages = dict(system='Frame the supplied topic.', prompt='A bounded research question.')
            assert model.context_fits(**messages, batch_target=True)
            payload, receipt, usage = model.call(**messages)
            return build_research_scope(topic=topic['topic'], intent=topic['intent'], **payload), receipt, usage
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = frame
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        loop.pause(created_at=f.NOW)
        loop.resume(created_at=f.NOW)
        transport.interrupt = False
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 1
        assert len(probe_states) == 3 and len(set(probe_states)) == 1
        assert store.verify()['verdict'] == 'passed'


def test_atom_partitions_preserve_sources_roles_and_total_quota():
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    class Probe:
        def context_fits(self, *, system, prompt, batch_target=False):
            return len(json.loads(prompt)['source_clauses']) <= 2
    port = DeepSeekEvidenceProposer(Probe())
    chunks = [dict(chunk_id=f'chunk-{i}', text=f'Treatment improved measured accuracy in cohort {i}.')
              for i in range(5)]
    arguments = dict(candidate={'candidate_id': 'source'}, roles=['core'], chunks=chunks)
    batches = port.atom_batches(**arguments, max_atoms=7)
    assert [len(group) for group, _ in batches] == [2, 2, 1]
    assert [limit for _, limit in batches] == [3, 2, 2]
    assert [chunk for group, _ in batches for chunk in group] == chunks
    assert port.atom_batches(**arguments, max_atoms=2) == [(chunks, 2)]


def _attach_coverage_reviewer(store, loop, responses=None):
    from itertools import repeat
    import control_fixture as f
    from test_agent_output_feedback import Transport, PARAMETERS
    from edara.agent.model_transport import NativeResearchJSONModel
    from edara.agent.model_budget_state import read_model_authorization
    if responses is None:
        responses = repeat(json.dumps(dict(constraints_preserved=True, counterevidence_preserved=True,
                                          boundaries_preserved=True, missing_spans=[])))
    identity = read_model_authorization(store.view())['roles']['scientific_reviewer']['identity']
    transport = Transport(store, identity, responses)
    loop.model_ports = (*loop.model_ports, NativeResearchJSONModel(transport, role='scientific_reviewer',
        context_factory=f.context_factory, parameters=PARAMETERS))
    return transport


def _summary_fixture(store, *, initialize=False, narrative_prefix=''):
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    from edara.agent.research_contracts import build_research_scope
    from edara.agent.research_context import NativeResearchContext
    loop, policy, *_ = setup(store, initialize=initialize)
    transport = attach_proposer(store, loop, [])
    model = loop.model_ports[0]
    _attach_coverage_reviewer(store, loop)
    narrative = narrative_prefix + ''.join('Source background paragraph %04d. ' % i for i in range(1500))
    prompt = json.dumps(dict(description=narrative, constraints=['Do not infer causality.'],
                             counterevidence=['Negative observations must remain visible.']))
    model.context_factory = NativeResearchContext(encoder=None, mode='lexical_baseline',
        chunk_spans=lambda text: [(0, len(text))])
    model.context_factory.synchronize(store)
    def frame(topic):
        payload, receipt, usage = model.call(system='Frame the supplied topic.', prompt=prompt)
        return build_research_scope(topic=topic['topic'], intent=topic['intent'], **payload), receipt, usage
    loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = frame
    return loop, policy, transport


def test_summary_partition_fits_smaller_independent_reviewer(tmp_path, monkeypatch):
    import control_fixture as f
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.context_management import pending_plans, pieces, summaries
    from edara.agent.context_summary_coverage import context

    initialize = f.initialize_task
    def smaller_reviewer(store, root):
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        authorization['roles']['scientific_reviewer']['request_input_token_bound'] = 3000
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(authorization)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', smaller_reviewer)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport = _summary_fixture(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, plan = pending_plans(store.view())[0]
        assert plan['batch_target'] == 750
        partitions = pieces(plan)
        assert partitions
        for piece in partitions:
            captured = context(store.view(), plan, piece, {'spans': [[0, 32]]})
            assert captured['token_count'] <= 3000
        transport.responses = iter([json.dumps({'spans': [[0, 32]]})])
        obtain = transport.obtain
        def require_json_instruction(call_id):
            request = store.read_object(ObjectRef.parse(transport.journal.record(call_id)['request_ref']))
            # JSON-mode providers require a literal JSON instruction, even
            # when the prompt already contains an example object.
            assert any('json' in message['content'].lower() for message in request['messages'])
            return obtain(call_id)
        monkeypatch.setattr(transport, 'obtain', require_json_instruction)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert len(summaries(store.view(), ref)) == 1
        assert transport.sends == 1
        assert store.verify()['verdict'] == 'passed'
        loop.model_ports[0].context_factory.close()


def test_production_topic_entry_summarizes_and_reuses_committed_source(tmp_path, monkeypatch):
    import hashlib
    from itertools import repeat
    import control_fixture as f
    import test_agent_task_state as task_fixture
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.research_evidence_skills import build_research_topic_input, QUERY_PLAN_CAPABILITY
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.context_management import pending_plans, pieces, summaries
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.research_history import context_provenance

    narrative = ''.join('Assay background observation %04d. ' % i for i in range(1450)).strip()
    topic = build_research_topic_input(topic='Aqueous assay calibration',
        intent='Compare calibration stability; development data only.', source_id='large-topic',
        source_sha256=hashlib.sha256(narrative.encode()).hexdigest(), source_text=narrative)
    monkeypatch.setattr(task_fixture, 'topic', lambda: topic)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, repeat(json.dumps({'spans': [[0, 32]]})))
        alternatives = []
        def choose_context_route(view, default):
            actions = {a['capability_id']: a for a in view['legal_actions']}
            if 'context.reuse' not in actions:
                return default
            alternatives.append(set(actions))
            if len(alternatives) == 1:
                return actions['context.continue']
            return actions['context.reuse']
        policy.transport.choose_action = choose_context_route
        reviewer = _attach_coverage_reviewer(store, loop)
        context = NativeResearchContext(encoder=None, mode='lexical_baseline',
            chunk_spans=lambda text: [(0, len(text))])
        loop.model_ports[0].context_factory = context
        context.synchronize(store)
        loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, plan = pending_plans(store.view())[0]
        original_query = json.loads(plan['prompt'])
        assert original_query['topic_input'] == topic
        count = len(pieces(plan))
        assert count > 1 and transport.sends == 0
        for _ in range(count):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert not pending_plans(store.view()), loop.status()
        rows = summaries(store.view(), ref)
        reused = [row for row in rows if row['implementation'] == 'reused-extractive-summary/v1']
        assert alternatives and {'context.reuse', 'context.continue'} <= alternatives[0]
        assert reused and transport.sends == reviewer.sends == count - len(reused)
        transport.responses = iter([json.dumps(SCOPE)])
        loop.step(created_at=f.NOW, policy_model=policy)
        assert len(read_skill_executions(store.view())) == 1
        managed = json.loads(transport.prompts[-1])
        assert managed['query']['topic_input']['topic'] == topic['topic']
        assert managed['query']['topic_input']['intent'] == topic['intent']
        assert managed['query']['instruction'] == original_query['instruction']
        sends = transport.sends
        # A different scientific operation reads the same immutable topic.
        from edara.agent.research_model_ports import DeepSeekEvidenceProposer
        loop.registry.resolve(QUERY_PLAN_CAPABILITY).proposer = DeepSeekEvidenceProposer(loop.model_ports[0])
        loop.step(created_at=f.NOW, policy_model=policy)
        # Policy first commits the query node, then executes that selected node.
        assert not pending_plans(store.view())
        loop.step(created_at=f.NOW, policy_model=policy)
        _, next_ref, next_plan = pending_plans(store.view())[0]
        assert next_plan['operation_id'] != plan['operation_id']
        for _ in pieces(next_plan):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert not pending_plans(store.view()), loop.status()
        assert transport.sends == sends
        assert all(row['implementation'] == 'reused-extractive-summary/v1'
                   for row in summaries(store.view(), next_ref))
        assert context_provenance(store.view(), next_ref.sha256)[0]['calls'] == []
        assert store.verify()['verdict'] == 'passed'
        context.close()


def test_summary_batches_resume_original_turn_without_repeating_received_calls(tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    import control_fixture as f
    from test_agent_output_feedback import SCOPE
    from edara.agent.context_management import pieces, pending_plans
    from edara.agent.turn_state import pending_turn
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.research_history import history_report, explain_report
    from edara.agent.research_context import validate_source_coverage

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport = _summary_fixture(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert pending_turn(store.view()) is None
        _, plan_ref, plan = pending_plans(store.view())[0]
        count = len(pieces(plan))
        assert count > 1 and not read_skill_executions(store.view())
        assert len(store.view().references('context_batches')) == count
        before = store.head()
        no_sources = MemoryResult(MemoryQuery(before, 'proposer', plan['snapshot']['research_scope'], 'scope'),
                                 'b'*64, (), 'lexical_baseline')
        forged = build_context_capsule(no_sources, instructions=plan['system'],
            model_identity=plan['budget']['model_identity'], count_tokens=request_token_upper_bound,
            tokenizer_identity=plan['budget']['tokenizer_identity'], token_limit=300000,
            request_token_limit=300000, request_prompt=plan['prompt'], compact_request=True, capture_sources=True)
        invocation = store.read_object(ObjectRef.parse(plan['prepared_ref']))['invocation']['invocation_id']
        with pytest.raises(StateStoreError, match='complete required source set'):
            validate_source_coverage(store.view(), forged, invocation=invocation)
        transport.responses = iter([json.dumps({'spans': [[0, 32]]})])
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 1
        assert pending_turn(store.view())['selected_action']['action_type'] == 'context_management'
        loop.model_ports[0].context_factory.close()
        index = store.root / 'indexes' / 'research.sqlite3'
        assert index.is_file()
        index.unlink()
        assert history_report(store, before)['context_management'][0]['summaries'] == []
        assert store.verify()['verdict'] == 'passed'
    _resume_summary(tmp_path, monkeypatch, before, count, plan_ref)


@pytest.mark.parametrize('rejections', [1, 3])
def test_summary_with_omitted_conditions_cannot_release_scientific_request(tmp_path, rejections):
    import control_fixture as f
    from edara.agent.context_management import pending_plans, management_results, summaries
    from edara.agent.execution_state import read_skill_executions
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport = _summary_fixture(store, initialize=True,
            narrative_prefix='Source background paragraph only. Only applies to adults; negative replication failed. ')
        loop.step(created_at=f.NOW, policy_model=policy)
        _, plan_ref, _ = pending_plans(store.view())[0]
        transport.responses = iter([json.dumps({'spans': [[0, 32]]})])
        loop.model_ports[1].transport.responses = iter([json.dumps(dict(constraints_preserved=False,
            counterevidence_preserved=False, boundaries_preserved=False, missing_spans=[[33, 64]]))])
        loop.step(created_at=f.NOW, policy_model=policy)
        result = management_results(store.view(), plan_ref)[-1]
        assert result['status'] == 'invalid' and result['coverage_call_id'] is not None
        assert not summaries(store.view(), plan_ref) and not read_skill_executions(store.view())
        assert store.view().reference('context_resolutions', plan_ref.sha256) is None
        from edara.agent.context_management import summary_feedback
        feedback = summary_feedback(store.view(), plan_ref, 0)
        assert feedback['coverage']['missing_spans'] == [[33, 64]]
        assert feedback['coverage']['counterevidence_preserved'] is False
        if rejections == 3:
            transport.responses = iter([json.dumps({'spans': [[0, 32]]})] * 2)
            loop.model_ports[1].transport.responses = iter([json.dumps(dict(constraints_preserved=False,
                counterevidence_preserved=False, boundaries_preserved=False, missing_spans=[[33, 64]]))] * 2)
            for _ in range(2):
                loop.step(created_at=f.NOW, policy_model=policy)
            assert not summaries(store.view(), plan_ref)
            loop.step(created_at=f.NOW, policy_model=policy)
            row = summaries(store.view(), plan_ref)[0]
            assert row['implementation'] == 'source-retention/v1'
            assert row['call_id'] is None and row['payload'] == {}
            assert transport.sends == 3
            assert loop.status()['status'] == 'running'
            assert store.verify()['verdict'] == 'passed'
            loop.model_ports[0].context_factory.close()
            return
        transport.responses = iter([json.dumps({'spans': [[0, 85]]})])
        loop.model_ports[1].transport.responses = iter([json.dumps(dict(constraints_preserved=True,
            counterevidence_preserved=True, boundaries_preserved=True, missing_spans=[]))])
        loop.step(created_at=f.NOW, policy_model=policy)
        row = summaries(store.view(), plan_ref)[0]
        call = store.view().get('model_calls', row['call_id'])
        request = store.read_object(ObjectRef.parse(call['request_ref']))
        captured = store.read_object(ObjectRef.parse(request['context_ref']))
        assert json.loads(context_query(captured))['previous_attempt'] == feedback
        assert store.verify()['verdict'] == 'passed'
        loop.model_ports[0].context_factory.close()


@pytest.mark.parametrize('parseable', [False, True])
def test_truncated_output_gets_policy_management_and_resumes_without_failed_science(tmp_path, monkeypatch, parseable):
    import base64
    import control_fixture as f
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.context_management import pending_plans
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.output_feedback import feedbacks
    from edara.agent.turn_state import pending_turn
    from edara.agent.research_history import history_report

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, [json.dumps(SCOPE) if parseable else '{', json.dumps(SCOPE)])
        save = transport.journal.save_response
        def save_truncated(call_id, raw, *, usage):
            if transport.sends == 0:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
                raw = canonical_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', save_truncated)
        assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
        _, plan_ref, plan = pending_plans(store.view())[0]
        assert plan['cause'] == 'output_truncated'
        assert not feedbacks(store.view()) and not read_skill_executions(store.view())
        assert pending_turn(store.view()) is None and transport.sends == 1
        failed_call = store.view().get('model_calls', plan['call_id'])
        original_raw = store.read_blob(ObjectRef.parse(failed_call['response_ref']))
        loop.step(created_at=f.NOW, policy_model=policy)
        assert not pending_plans(store.view()) and transport.sends == 1
        assert pending_turn(store.view())['selected_action']['action_type'] == 'execute_skill'
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 2
        assert not read_skill_executions(store.view())
        repaired_requests = [store.read_object(ref) for _, ref in store.view().references('model_requests')
                             if store.read_object(ref).get('schema_version') == 'edara.agent-model-request/v2']
        assert repaired_requests and all(
            request['parameter_adjustment']['reason'] == 'provider_confirmed_output_truncation'
            for request in repaired_requests)
        assert store.verify()['verdict'] == 'passed'

    with f.open_store(tmp_path) as store:
        loop, policy, *_ = setup(store)
        transport = attach_proposer(store, loop, [])
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 0 and not feedbacks(store.view())
        executions = read_skill_executions(store.view())
        assert len(executions) == 1 and executions[0]['skill_result']['status'] == 'completed'
        assert executions[0]['skill_result']['usage']['model_calls'] == 1
        calls = [store.read_object(ref) for _, ref in store.view().references('model_calls')]
        scientific = [call for call in calls if ':model:proposer:' in
                      store.read_object(ObjectRef.parse(call['request_ref']))['operation_id']]
        assert len(scientific) == 2 and all(call['phase'] == 'committed' for call in scientific)
        assert store.read_blob(ObjectRef.parse(failed_call['response_ref'])) == original_raw
        management = history_report(store)['context_management'][0]
        assert management['resolved'] and management['calls'][0]['usage']['total_tokens'] == 7
        assert store.verify()['verdict'] == 'passed'

def test_output_regeneration_input_pressure_uses_the_same_summary_route(tmp_path, monkeypatch):
    import base64
    from unittest.mock import patch
    import control_fixture as f
    from test_agent_output_feedback import setup, attach_proposer, SCOPE
    from edara.agent.context_management import pending_plans, pieces
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.output_feedback import feedbacks
    from edara.agent.research_context import NativeResearchContext
    from edara.agent.research_contracts import build_research_scope
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY
    from edara.agent.task_state import CAPSULE_SCHEMA

    initialize = f.initialize_task
    def bounded_task(store, root):
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        authorization['roles']['proposer']['request_input_token_bound'] = 12000
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(authorization)).as_dict()
        initialize(store, root)

    with f.open_store(tmp_path, create=True) as store:
        with patch.object(f, 'initialize_task', bounded_task):
            loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, ['{'])
        model = loop.model_ports[0]
        _attach_coverage_reviewer(store, loop)
        model.context_factory = NativeResearchContext(encoder=None, mode='lexical_baseline',
                                                     chunk_spans=lambda text: [(0, len(text))])
        narrative = ''.join('Source background %04d. ' % i for i in range(1000))
        original_prompt = []
        def frame(topic):
            system = 'Frame the supplied topic.'
            if not original_prompt:
                def prompt(size):
                    return json.dumps(dict(description=narrative[:size], constraints=['Do not infer causality.'],
                                           counterevidence=['Negative observations must remain visible.']))
                low, high = 0, len(narrative)
                while low < high:
                    middle = (low + high + 1) // 2
                    if model.context_fits(system=system, prompt=prompt(middle)):
                        low = middle
                    else:
                        high = middle - 1
                original_prompt.append(prompt(low - 64))
            payload, receipt, usage = model.call(system=system, prompt=original_prompt[0])
            return build_research_scope(topic=topic['topic'], intent=topic['intent'], **payload), receipt, usage
        loop.registry.resolve(TOPIC_FRAME_CAPABILITY).proposer.frame = frame
        save = transport.journal.save_response
        def truncate_first(call_id, raw, *, usage):
            if transport.sends == 0:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
                raw = canonical_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', truncate_first)
        for _ in range(3):
            assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
        _, input_ref, input_plan = pending_plans(store.view())[0]
        assert input_plan['cause'] == 'input_capacity' and ':output:' in input_plan['operation_id']
        assert input_plan['prompt'] == original_prompt[0] and transport.sends == 1
        count = len(pieces(input_plan))
        assert count > 0
        transport.responses = iter([json.dumps({'spans': [[0, 32]]})] * count + [json.dumps(SCOPE)])
        for _ in range(count + 1):
            assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
        assert not pending_plans(store.view()) and not feedbacks(store.view())
        assert len(read_skill_executions(store.view())) == 1
        assert transport.sends == count + 2
        assert 'Do not infer causality.' in transport.prompts[-1]
        assert 'Negative observations must remain visible.' in transport.prompts[-1]
        assert 'Generate a complete compact result' in transport.prompts[-1]
        assert store.view().reference('context_resolutions', input_ref.sha256) is not None
        assert store.verify()['verdict'] == 'passed'
        model.context_factory.close()


def _resume_summary(tmp_path, monkeypatch, before, count, plan_ref):
    import subprocess
    import sys
    from pathlib import Path
    import control_fixture as f
    from test_agent_output_feedback import SCOPE
    from edara.agent.context_management import pending_plans
    from edara.agent.turn_state import pending_turn
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.research_history import history_report, explain_report
    # A fresh process has no fake responses: recovery must use the journal.
    worker = """
import sys
sys.path.insert(0, sys.argv[1])
import control_fixture as f
from test_agent_context_management import _summary_fixture
with f.open_store(sys.argv[2]) as store:
    loop, policy, transport = _summary_fixture(store)
    loop.step(created_at=f.NOW, policy_model=policy)
    assert transport.sends == 0
    assert store.verify()['verdict'] == 'passed'
"""
    result = subprocess.run([sys.executable, '-c', worker, str(Path(__file__).parent), str(tmp_path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    with f.open_store(tmp_path) as store:
        loop, policy, transport = _summary_fixture(store)
        transport.responses = iter([json.dumps({'spans': [[0, 32]]})]*(count - 1) + [json.dumps(SCOPE)])
        commit = store.commit
        checked = []
        def reject_forged_result(expected, batch):
            from edara.agent.store_v2 import CommitBatch, StateUpdate, digest
            updates = [u for u in batch.updates if u.collection == 'context_management']
            if updates and not checked:
                update = updates[0]
                value = store.read_object(update.value)
                for defect in ('invalid', 'sequence', 'premature_completion'):
                    # Use a non-final batch here; its truthful status is in_progress.
                    bad = dict(value)
                    if defect == 'invalid':
                        bad.update(status='invalid', diagnostic='forged failure')
                    elif defect == 'sequence':
                        bad['sequence'] += 1
                    else:
                        bad['status'] = 'completed'
                    bad_ref = store.put_object('context_management', bad)
                    changed = tuple(StateUpdate(u.collection, digest(bad) if u.collection == 'context_management' else u.key,
                                                bad_ref) if u.value == update.value else u for u in batch.updates)
                    with pytest.raises(StateStoreError):
                        commit(expected, CommitBatch(changed, reason=batch.reason, audit_refs=batch.audit_refs))
                checked.append(True)
            return commit(expected, batch)
        monkeypatch.setattr(store, 'commit', reject_forged_result)
        for _ in range(count - 1):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert not pending_plans(store.view())
        assert pending_turn(store.view())['selected_action']['action_type'] == 'execute_skill'
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == count and checked
        assert read_skill_executions(store.view())[-1]['skill_result']['status'] == 'completed'
        assert 'Do not infer causality.' in transport.prompts[-1]
        assert 'Negative observations must remain visible.' in transport.prompts[-1]
        historical = history_report(store, before)['context_management'][0]
        assert historical['summaries'] == [] and not historical['resolved']
        current = explain_report(store, plan_ref.sha256)['context_management'][0]
        assert current['resolved'] and len(current['calls']) == count * 2
        assert len(current['summaries']) == len(current['batches']) == count
        loop.model_ports[0].context_factory.close()
        assert store.verify()['verdict'] == 'passed'


def test_truncated_field_repair_uses_latest_capacity_evidence(tmp_path, monkeypatch):
    import base64
    import control_fixture as f
    from test_agent_output_feedback import setup, attach_proposer, SCOPE, Transport, PARAMETERS, choose_repair
    from edara.agent.context_management import pending_plans
    from edara.agent.output_feedback import feedbacks
    from edara.agent.native_policy import NativePolicyModel
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = setup(store, initialize=True)
        transport = attach_proposer(store, loop, [
            json.dumps({'wrong_field':'preserve invalid source'}), '{', json.dumps(SCOPE)])
        save = transport.journal.save_response
        def save_second_truncated(call_id, raw, *, usage):
            if transport.sends == 1:
                envelope = json.loads(raw)
                response = json.loads(base64.b64decode(envelope['provider_response_base64']))
                response['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_bytes(response)).decode()
                raw = canonical_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', save_second_truncated)
        loop.step(created_at=f.NOW, policy_model=policy)
        original_feedback = feedbacks(store.view())
        assert len(original_feedback) == 1
        chooser = NativePolicyModel(Transport(store, f.POLICY_IDENTITY, [choose_repair]),
            context_factory=f.context_factory, parameters=PARAMETERS)
        loop.step(created_at=f.NOW, policy_model=chooser)
        loop.step(created_at=f.NOW, policy_model=policy)
        _, plan_ref, plan = pending_plans(store.view())[0]
        assert plan['cause'] == 'output_truncated' and transport.sends == 2
        truncated = store.view().get('model_calls', plan['call_id'])
        saved_raw = store.read_blob(ObjectRef.parse(truncated['response_ref']))
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        requests = [store.read_object(ref) for _, ref in store.view().references('model_requests')
            if store.read_object(ref)['model_identity'] == transport.identity]
        managed = next(r for r in requests if ':output:' in r['operation_id'])
        assert managed['parameters']['max_tokens'] == 40
        assert managed['parameter_adjustment']['source_call_id'] == plan['call_id']
        assert managed['parameter_adjustment']['reason'] == 'provider_confirmed_output_truncation'
        assert feedbacks(store.view()) == original_feedback
        assert store.read_blob(ObjectRef.parse(truncated['response_ref'])) == saved_raw
        assert transport.sends == 3 and not pending_plans(store.view())
        assert store.verify()['verdict'] == 'passed'
