"""Fixed catalogue IDs stay separate from Kernel bindings across repair and recovery."""
import copy
import json
from types import SimpleNamespace

import pytest

import control_fixture as f
from edara.agent.native_policy import NativePolicyModel
from edara.agent.output_feedback import feedbacks
from edara.agent.parameterized_planning import bind_selection, catalogue, model_materials
from edara.agent.plan_state import read_plan
from edara.agent.policy import POLICY_VIEW_V4_SCHEMA, policy_messages
from edara.agent.policy_input_context import original_view
from edara.agent.research_memory import ContextBudgetExceeded
from edara.agent.store_v2 import ObjectRef, StateStoreError, digest
from edara.agent.turn_state import pending_turn
from edara.errors import ArtifactValidationError
from test_agent_output_feedback import PARAMETERS, Transport
from test_agent_policy_adapter import _native_view


def _material(capability, suffix):
    binding = dict(dependencies=['node-' + suffix],
                   material_ids=['parsed:' + suffix], query_index=None)
    return dict(material_id='m-' + digest(dict(capability=capability, **binding))[:16],
                capability_id=capability, binding=binding,
                description='Inspect the independently reviewed source ' + suffix)


def _catalogue():
    return [_material(capability, suffix) for capability, suffix in (
        ('evidence.statement.extract', 'evidence-a'),
        ('evidence.statement.extract', 'evidence-b'),
        ('literature.identity.merge', 'merge-a'),
        ('literature.identity.merge', 'merge-b'),
    )]


def _diagnostic(error):
    text = str(error)
    return json.JSONDecoder().raw_decode(text[text.index('{'):])[0]


def _selection(prompt, ids=None):
    view = json.loads(prompt)['policy_view']
    material = next(m for m in view['materials']
                    if m['capability_id'] == 'literature.query.plan')
    intent = {k: v for k, v in view['research_intent'].items()
              if k not in {'schema_version', 'intent_id'}}
    return json.dumps(dict(schema_version='edara.agent-skill-selection/v1',
        capability_id=material['capability_id'], reason_code='choose_current_catalogue',
        material_ids=[material['material_id']] if ids is None else ids,
        research_intent=intent))


def _policy(store, responses, *, paged=False):
    transport = Transport(store, f.POLICY_IDENTITY, responses)

    def context_factory(view, **kwargs):
        body = json.loads(kwargs['prompt'])
        if paged and body.get('policy_view', {}).get('materials') and 'catalogue_page' not in body:
            raise ContextBudgetExceeded('Exercise the source-bound paginated request.')
        return f.context_factory(view, **kwargs)

    return NativePolicyModel(transport, context_factory=context_factory,
                             parameters=PARAMETERS), transport


def test_model_catalogue_preserves_descriptions_without_exposing_internal_bindings():
    materials = _catalogue()
    original = copy.deepcopy(materials)
    expected = [{k: m[k] for k in ('material_id', 'capability_id', 'description')}
                for m in materials]
    assert model_materials(materials) == expected
    fixed = _native_view() | dict(schema_version=POLICY_VIEW_V4_SCHEMA, materials=materials)
    _, prompt = policy_messages(fixed)
    body = json.loads(prompt)
    assert body['policy_view']['materials'] == expected
    assert body['policy_view_ref']['object_schema'] == POLICY_VIEW_V4_SCHEMA
    assert 'materials[].material_id' in body['instructions']
    assert all(m['binding']['material_ids'][0] not in prompt for m in materials)
    assert materials == original


@pytest.mark.parametrize('invalid', ['wrong_skill', 'stale', 'internal_reference'])
def test_rejected_materials_report_only_current_ids_for_selected_skill(invalid):
    materials = _catalogue()
    wrong = {'wrong_skill': materials[2]['material_id'], 'stale': 'm-stale-from-old-view',
             'internal_reference': materials[0]['binding']['material_ids'][0]}[invalid]
    action = {'capability_id': 'evidence.statement.extract'}
    with pytest.raises(ArtifactValidationError) as error:
        bind_selection({'materials': materials}, action, [wrong])
    assert _diagnostic(error.value) == dict(capability_id=action['capability_id'],
        rejected_material_ids=[wrong],
        allowed_material_ids=sorted(m['material_id'] for m in materials[:2]))


def test_merge_accepts_multiple_catalogue_ids_and_resolves_their_exact_bindings():
    materials = _catalogue()
    fixed = _native_view() | {'materials': materials}
    selected = materials[2:]
    node, sources = bind_selection(fixed, {'capability_id': 'literature.identity.merge'},
                                  [m['material_id'] for m in reversed(selected)])
    assert node['capability_id'] == 'literature.identity.merge'
    assert node['dependencies'] == ['node-merge-a', 'node-merge-b']
    assert sources == ['parsed:merge-a', 'parsed:merge-b']
    assert not any('evidence-' in value for value in node['dependencies'] + sources)


def test_focus_projection_exposes_compatibility_groups_without_making_them_selectable():
    materials = []
    for atom, review in (('atom-a', 'review-one'), ('atom-b', 'review-one'), ('atom-c', 'review-two')):
        binding = dict(dependencies=[review], material_ids=[atom], query_index=None)
        capability = 'literature.atom.focus'
        materials.append(dict(material_id='m-' + digest(dict(capability=capability, **binding))[:16],
            capability_id=capability, binding=binding, description='Focus on reviewed ' + atom))
    projected = model_materials(materials)
    assert projected[0]['compatibility_group'] == projected[1]['compatibility_group']
    assert projected[0]['compatibility_group'] != projected[2]['compatibility_group']
    assert all('binding' not in item and 'review-one' not in json.dumps(item) for item in projected)
    fixed = _native_view() | {'materials': materials}
    action = {'capability_id': 'literature.atom.focus'}
    node, selected = bind_selection(fixed, action, [m['material_id'] for m in materials[:2]])
    assert node['dependencies'] == ['review-one'] and selected == ['atom-a', 'atom-b']
    with pytest.raises(ArtifactValidationError, match='one reviewed atom set'):
        bind_selection(fixed, action, [materials[0]['material_id'], materials[2]['material_id']])
    with pytest.raises(ArtifactValidationError) as error:
        bind_selection(fixed, action, [projected[0]['compatibility_group']])
    assert _diagnostic(error.value)['allowed_material_ids'] == sorted(m['material_id'] for m in materials)


def test_policy_corrects_material_selection_from_actual_feedback_and_retains_failed_response(tmp_path):
    submitted = []

    def wrong(prompt):
        text = _selection(prompt, ['gap:internal-source-not-a-catalogue-id'])
        submitted.append(text)
        return text

    def correct(prompt):
        body = json.loads(prompt)
        view = body['policy_view']
        prior = view['prior_policy_failure']
        detail = _diagnostic(next(iter(prior['errors'].values())))
        assert detail['capability_id'] == 'literature.query.plan'
        assert detail['rejected_material_ids'] == ['gap:internal-source-not-a-catalogue-id']
        assert detail['allowed_material_ids'] == sorted(m['material_id'] for m in view['materials']
                                                       if m['capability_id'] == detail['capability_id'])
        assert all('binding' not in m for m in view['materials'])
        return _selection(prompt, detail['allowed_material_ids'][:1])

    with f.open_store(tmp_path, create=True) as store:
        loop, initial, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=initial)
        policy, transport = _policy(store, [wrong, correct])
        assert loop.select_next(created_at=f.NOW, policy_model=policy) is None
        failure = feedbacks(store.view())[0]
        failed_call = transport.journal.record(failure['call_ids'][0])
        response_ref = ObjectRef.parse(failed_call['response_ref'])
        original_response = store.read_blob(response_ref)
        assert transport.obtain(failed_call['call_id'])[0] == submitted[0]
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert turn['selected_action']['capability_id'] == 'literature.query.plan'
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert pending_turn(store.view()) is None
        assert any(n['capability_id'] == 'literature.query.plan' and n['state'] == 'verified'
                   for n in read_plan(store.view())['nodes'])
        assert transport.sends == 2
        assert feedbacks(store.view()) == [failure]
        assert store.read_blob(response_ref) == original_response
        assert transport.journal.record(failed_call['call_id'])['phase'] == 'committed'
        assert store.verify()['verdict'] == 'passed'


def test_repeated_invalid_material_selection_pauses_before_a_fourth_call(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, initial, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=initial)
        wrong = lambda prompt: _selection(prompt, ['parsed:unselectable-internal-reference'])
        policy, transport = _policy(store, [wrong] * 3)
        for _ in range(4):
            loop.step(created_at=f.NOW, policy_model=policy)
        failures = feedbacks(store.view())
        assert len(failures) == transport.sends == 3
        assert len({failure['semantic_key'] for failure in failures}) == 1
        assert loop.status()['status'] == 'paused'
        assert loop.status()['reason_code'] == 'policy_output_stagnation'
        assert pending_turn(store.view()) is None
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('paged', [False, True])
def test_projected_material_response_recovers_complete_binding_without_resend(tmp_path, paged):
    with f.open_store(tmp_path, create=True) as store:
        loop, initial, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=initial)
        policy, transport = _policy(store, [_selection], paged=paged)
        transport.interrupt = True
        with pytest.raises(InterruptedError, match='response saved'):
            loop.select_next(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 1
        body = json.loads(transport.prompts[0])
        assert ('catalogue_page' in body) is paged
        assert all('binding' not in m for m in body['policy_view']['materials'])
        fixed = original_view(store.view(), transport.prompts[0])
        assert all('binding' in m for m in fixed['materials'])
        assert store.read_object(ObjectRef.parse(body['policy_view_ref'])) == fixed
        choice = json.loads(_selection(transport.prompts[0]))
        selected = next(m for m in fixed['materials'] if m['material_id'] == choice['material_ids'][0])
    with f.open_store(tmp_path) as store:
        loop, *_ = f.setup(store)
        policy, transport = _policy(store, [], paged=paged)
        assert policy.pending_view() == fixed
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 0
        assert turn['policy_decision']['material_ids'] == choice['material_ids']
        assert turn['policy_decision']['add_nodes'][0]['dependencies'] == selected['binding']['dependencies']
        assert store.read_object(ObjectRef.parse(turn['policy_view_ref'])) == fixed
        assert all(transport.journal.record(call_id)['phase'] == 'committed'
                   for call_id in policy.last_call_ids)
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('paged', [False, True])
def test_recovery_chain_rejects_changed_projection_or_complete_view_reference(tmp_path, monkeypatch, paged):
    from edara.agent.context_encoding import capsule_body, render_body
    from edara.agent.policy_output_context import call_chain

    with f.open_store(tmp_path, create=True) as store:
        loop, initial, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=initial)
        policy, transport = _policy(store, [_selection], paged=paged)
        transport.interrupt = True
        with pytest.raises(InterruptedError, match='response saved'):
            loop.select_next(created_at=f.NOW, policy_model=policy)
        fixed = original_view(store.view(), transport.prompts[0])
        call_id = next(key for key, ref in store.view().references('model_calls')
                       if store.read_object(ref)['phase'] == 'received')
        call = transport.journal.record(call_id)
        request = store.read_object(ObjectRef.parse(call['request_ref']))
        captured_ref = ObjectRef.parse(request['context_ref'])
        read_object = store.read_object
        captured = read_object(captured_ref)
        state = store.view()
        assert call_chain(state, call_id, fixed) == [call_id]

        for changed in ('description', 'material_id', 'policy_view_ref'):
            forged = copy.deepcopy(captured)
            body = capsule_body(forged)
            query = body['query'] if isinstance(body['query'], dict) else json.loads(body['query'])
            if changed == 'policy_view_ref':
                query['policy_view_ref']['sha256'] = '0' * 64
            else:
                query['policy_view']['materials'][0][changed] = 'changed-after-model-response'
            body['query'] = query if isinstance(body['query'], dict) else json.dumps(query)
            forged['messages'][1]['content'] = render_body(
                body, references=forged.get('query_encoding') == 'references')

            # Simulate a changed captured request after storage decoding. This
            # exercises request-to-catalogue binding beyond blob hash checks.
            with monkeypatch.context() as patch:
                patch.setattr(store, 'read_object', lambda ref: forged if ref == captured_ref else read_object(ref))
                with pytest.raises(StateStoreError, match='Policy (original request differs|page changed)'):
                    call_chain(state, call_id, fixed)
        assert transport.sends == 1
        assert transport.journal.record(call_id)['phase'] == 'received'
        assert store.read_object(captured_ref) == captured
        assert store.verify()['verdict'] == 'passed'


def _source_context(nodes, outputs, documents, capability, monkeypatch):
    from edara.agent import research_capability_routing as routing
    monkeypatch.setattr(routing, 'outputs_by_node', lambda _: outputs)
    monkeypatch.setattr(routing, 'execution_history', lambda _: [])
    return SimpleNamespace(plan={'revision': 1, 'nodes': nodes},
        store=SimpleNamespace(view=SimpleNamespace(references=lambda _: (), get=lambda *_: None)),
        workspace=SimpleNamespace(read_json=documents.__getitem__),
        task_root={'allowed_capabilities': [capability]})


def _source_node(name, capability, *, dependencies=(), state='verified'):
    return dict(node_id=name, capability_id=capability, state=state, dependencies=list(dependencies))


@pytest.mark.parametrize('blocked_source', [None, 'contraction-study'])
def test_projected_evidence_choices_distinguish_parsed_sources_for_the_same_gap(monkeypatch, blocked_source):
    from edara.agent import evidence_planning as planning
    nodes = [_source_node('focus', 'literature.atom.focus')]
    outputs = {'focus': {'focus_portfolio_sha256': 'focus'}}
    documents = {'focus': {'core': [], 'supporting': []}}
    for name, section in (('contraction-study', 'Contraction proof'), ('transfer-study', 'Transfer experiments')):
        nodes.append(_source_node(name, 'literature.pdf.parse'))
        outputs[name] = {'parsed_index_sha256': name + '-index'}
        documents[name + '-index'] = {'items': [name + '-paper']}
        documents[name + '-paper'] = dict(candidate_id=name, status='parsed', chunk_index_sha256=name + '-chunks')
        documents[name + '-chunks'] = {'chunks': [{'section': section}]}
    monkeypatch.setattr(planning, 'active_supplementation', lambda _: True)
    monkeypatch.setattr(planning, '_latest_gap', lambda _: ('gap', dict(atom_id='atom',
        required_relation='direct_validation', description='Missing independent validation')))
    monkeypatch.setattr(planning, 'evidence_gap_query_revision_available', lambda *_: False)
    context = _source_context(nodes, outputs, documents, 'evidence.statement.extract', monkeypatch)
    monkeypatch.setattr(planning, '_statement_exhausted',
                        lambda context, node: blocked_source in node['dependencies'])
    projected = model_materials(catalogue(planning.choices(context))[1])
    descriptions = [item['description'] for item in projected]
    assert len(descriptions) == (2 if blocked_source is None else 1)
    assert any('contraction-study' in text and 'Contraction proof' in text and 'transfer-study' not in text
               for text in descriptions) is (blocked_source is None)
    assert any('transfer-study' in text and 'Transfer experiments' in text and 'contraction-study' not in text
               for text in descriptions)
    assert all('Missing independent validation' in text for text in descriptions)


@pytest.mark.parametrize('capability', ['literature.atom.plan', 'literature.pdf.parse'])
def test_projected_reading_choices_preserve_source_and_reading_context(monkeypatch, capability):
    from edara.agent import atomization_planning as planning, discovery_planning
    nodes, outputs, documents = [], {}, {}
    for name, section in (('contraction-study', 'Contraction proof'), ('transfer-study', 'Transfer experiments')):
        if capability == 'literature.atom.plan':
            nodes.append(_source_node(name, 'literature.passage.rank'))
            outputs[name] = {'selection_index_sha256': name + '-index'}
            documents[name + '-index'] = {'items': [name + '-selection']}
            documents[name + '-selection'] = dict(query='Inspect ' + section,
                chunk_index_sha256=name + '-chunks', selected_chunk_ids=['selected'])
            documents[name + '-chunks'] = dict(candidate_id=name,
                chunks=[dict(chunk_id='selected', section=section), dict(chunk_id='other', section='Unselected appendix')])
        else:
            nodes.extend([_source_node(name, 'literature.fulltext.acquire'),
                          _source_node(name + '-failed', 'literature.pdf.parse', dependencies=[name], state='failed')])
            outputs[name] = {'fulltext_index_sha256': name + '-index'}
            documents[name + '-index'] = {'items': [name + '-receipt']}
            documents[name + '-receipt'] = dict(candidate_id=name, status='acquired', attempts=[{'reason_code': 'download_completed'}])
    monkeypatch.setattr(planning, 'active_atomization', lambda _, **kwargs: True)
    monkeypatch.setattr(planning, '_completed_passage_bindings', lambda _: [])
    monkeypatch.setattr(planning, '_retry_parse_allowed', lambda *_: True)
    monkeypatch.setattr(discovery_planning, 'choices', lambda *_, **__: [])
    context = _source_context(nodes, outputs, documents, capability, monkeypatch)
    descriptions = [item['description'] for item in model_materials(catalogue(planning.choices(context))[1])]
    assert len(descriptions) == 2
    # The first option also includes shared stage feedback, so inspect the
    # option's own source description independently of that shared history.
    descriptions = [text.split('\nStage 1 feedback: ', 1)[0] for text in descriptions]
    assert any('contraction-study' in text and 'transfer-study' not in text for text in descriptions)
    assert any('transfer-study' in text and 'contraction-study' not in text for text in descriptions)
    if capability == 'literature.atom.plan':
        assert any('Inspect Contraction proof' in text and 'Contraction proof' in text for text in descriptions)
        assert all('Unselected appendix' not in text for text in descriptions)
    else:
        assert all('acquired' in text and 'download_completed' in text for text in descriptions)


@pytest.mark.parametrize('capability', ['literature.identity.merge', 'literature.shortlist.verify'])
def test_projected_discovery_choices_identify_candidate_titles_and_review_context(monkeypatch, capability):
    from edara.agent import discovery_planning as planning
    nodes = [_source_node('topic', 'research.topic.frame')]
    outputs, documents = {}, {}
    for name, title in (('contraction-study', 'A contraction theorem'), ('transfer-study', 'A transfer evaluation')):
        candidate = {'candidate_id': name, 'title': title}
        if capability == 'literature.identity.merge':
            nodes.append(_source_node(name, 'literature.search', dependencies=['topic']))
            outputs[name] = {'search_receipt_sha256': name + '-receipt', 'candidate_count': 1}
            documents[name + '-receipt'] = dict(query_text='Find ' + title, candidates=[candidate],
                provider_attempts=[dict(status='completed', result_count=1)])
        else:
            nodes.append(_source_node(name, 'literature.screen', dependencies=['topic']))
            outputs[name] = {'review_sha256': name + '-review'}
            documents[name + '-review'] = dict(candidate_set_sha256=name + '-candidates',
                items=[dict(candidate_id=name, verdict='support_only')])
            documents[name + '-candidates'] = {'candidates': [candidate]}
    context = _source_context(nodes, outputs, documents, capability, monkeypatch)
    descriptions = [item['description'] for item in model_materials(catalogue(planning.choices(context))[1])]
    assert len(descriptions) == 2
    assert any('A contraction theorem' in text and 'A transfer evaluation' not in text for text in descriptions)
    assert any('A transfer evaluation' in text and 'A contraction theorem' not in text for text in descriptions)
    assert all(('Find ' if capability == 'literature.identity.merge' else 'support_only') in text
               for text in descriptions)


@pytest.mark.parametrize('case,blocked', [
    ('three_failures', True), ('two_failures', False), ('success', False),
    ('new_source', False), ('new_gap', False), ('new_plan', False),
    ('new_spec', False), ('legacy_menu', False),
])
def test_statement_menu_uses_execution_exhaustion(monkeypatch, case, blocked):
    from edara.agent import evidence_planning as planning, output_feedback, execution_state
    from edara.agent import stage_checkpoints, research_capability_routing as routing
    from edara.agent.runtime import package_sources
    from edara.agent.skill_contracts import canonical_sha256
    capability = 'evidence.statement.extract'
    spec = dict(capability_id=capability, skill_version='v5')
    inputs = dict(parsed_index_sha256='a'*64, parsed_index_sha256s=['a'*64],
                  evidence_gap_sha256='b'*64, evidence_plan_sha256='c'*64)
    original = dict(invocation_id='old', capability_id=capability,
                    skill_spec_sha256=canonical_sha256(spec), inputs=dict(inputs))
    history = [dict(skill_invocation=dict(original, invocation_id=str(i)),
                    skill_result=dict(status='failed', reason_code='model_output_invalid'))
               for i in range(2 if case == 'two_failures' else 3)]
    if case == 'success':
        history.append(dict(skill_invocation=dict(original, invocation_id='success'),
                            skill_result=dict(status='completed', reason_code='completed')))
    if case == 'new_source':
        inputs.update(parsed_index_sha256='d'*64, parsed_index_sha256s=['d'*64])
    if case == 'new_gap':
        inputs['evidence_gap_sha256'] = 'd'*64
    if case == 'new_plan':
        inputs['evidence_plan_sha256'] = 'd'*64
    if case == 'new_spec':
        spec['skill_version'] = 'v6'
    sources = dict(package_sources())
    if case == 'legacy_menu':
        sources['agent/evidence_planning.py'] = '0'*64
    view = SimpleNamespace(get=lambda *_: None,
        state_ref=SimpleNamespace(sequence=0), references=lambda _: [],
        reference=lambda collection, key: key if collection == 'executions' else None)
    context = SimpleNamespace(store=SimpleNamespace(view=view, source_manifest={'package_sources': sources}))
    monkeypatch.setattr(stage_checkpoints, 'effective_skill_specs', lambda _: [spec])
    monkeypatch.setattr(routing.EvidenceGraphCoordinator, 'prepare_invocation', lambda *args: dict(inputs))
    monkeypatch.setattr(execution_state, 'read_skill_executions', lambda _: history)
    monkeypatch.setattr(output_feedback, 'feedbacks', lambda _: [])
    before = copy.deepcopy(history)
    assert planning._statement_exhausted(context, {'node_id': 'new-selection'}) is blocked
    assert history == before
