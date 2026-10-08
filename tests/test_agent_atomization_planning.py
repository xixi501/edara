"""Offline choices and feedback exercise the real native selection/commit path."""
import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest
import control_fixture as f
from test_agent_discovery_planning import advance
from edara.agent.atomization_planning import selected_materials, _source_retry_allowed, _retry_parse_allowed
from edara.agent.parameterized_planning import turn_materials
from edara.agent.discovery_planning import prepare_discovery_batch
from edara.agent.plan_state import read_plan
from edara.agent.research_capability_routing import outputs_by_node
from edara.agent.native_routing import native_routing_context
from edara.agent.research_autonomy import build_research_plan_intent
from edara.agent.discovery_planning import _retire_plan_nodes
from edara.agent.research_evidence_skills import (
    SHORTLIST_VERIFY_CAPABILITY, FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY,
    PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY, ATOM_REVIEW_CAPABILITY, ATOM_FOCUS_CAPABILITY,
    EVIDENCE_QUERY_CAPABILITY, QUERY_PLAN_CAPABILITY,
)
from edara.agent.store_v2 import CommitBatch, StateUpdate, StateStoreError
from edara.agent.turn_state import pending_turn
from edara.errors import SearchAPIError


def shortlist(loop, policy):
    advance(loop, policy, SHORTLIST_VERIFY_CAPABILITY)
    loop.step(created_at=f.NOW, policy_model=policy)
    assert not any(n['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY for n in read_plan(loop.store.view())['nodes'])


def choose_one_source(view, default):
    return next(a for a in view['legal_actions'] if a['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY
                and len(selected_materials(a)) == 1)


def test_identity_unresolved_source_without_routes_is_not_resubmitted():
    candidate = {'candidate_id': 'source-without-route', 'access_locations': []}
    assert not _source_retry_allowed(candidate, {'status': 'identity_unresolved'})
    assert _source_retry_allowed(candidate, {'status': 'rate_limited'})
    assert _source_retry_allowed(
        {'candidate_id': 'source-with-route', 'access_locations': [{'url': 'https://example.test'}]},
        {'status': 'identity_unresolved'},
    )
    assert _source_retry_allowed(candidate, None)


def test_unavailable_source_is_not_resubmitted_without_a_new_route():
    candidate = {'candidate_id': 'blocked', 'access_locations': [
        {'provider': 'openalex', 'location_type': 'openalex_oa_pdf', 'locator': 'https://cambridge.test/a'}]}
    prior = {'status': 'unavailable', 'route_keys': [
        ('openalex', 'openalex_oa_pdf', 'https://cambridge.test/a')],
        'failure_reasons': ['route_host_not_allowed']}
    assert not _source_retry_allowed(candidate, prior)
    candidate['access_locations'].append(
        {'provider': 'crossref', 'location_type': 'landing_page', 'locator': 'https://doi.test/a'})
    assert _source_retry_allowed(candidate, prior)


def test_same_pdf_parser_config_and_input_fingerprint_has_no_retry(monkeypatch):
    from edara.pdf_process import parser_config_fingerprint, parser_fingerprint
    from edara.agent import research_capability_routing as routing
    from edara.agent.atomization_planning import PDF_PARSE_CAPABILITY

    dependency = 'fulltext-node'
    index_sha = 'a' * 64
    parsed_index_sha = 'e' * 64
    receipt_sha = 'f' * 64
    parsed_sha = 'b' * 64
    pdf_sha = 'c' * 64
    parser_version = 'runtime-' + parser_fingerprint()[:32]
    config_sha = parser_config_fingerprint()
    workspace = SimpleNamespace(read_json=lambda sha: {
        index_sha: {'items': [receipt_sha]},
        parsed_index_sha: {'items': [parsed_sha]},
        receipt_sha: {'status': 'acquired', 'pdf_sha256': pdf_sha},
        parsed_sha: {'status': 'failed', 'pdf_sha256': pdf_sha,
                     'parser_version': parser_version, 'error_code': 'dependency_missing'},
    }[sha])
    execution = {
        'skill_invocation': {
            'capability_id': PDF_PARSE_CAPABILITY,
            'inputs': {'fulltext_index_sha256': index_sha},
            'source_state_ref': {'sha256': 'd' * 64},
        },
        'skill_result': {'outputs': {
            'parsed_index_sha256': parsed_index_sha,
            'parser_config_sha256': config_sha,
        }},
    }
    monkeypatch.setattr(routing, 'execution_history', lambda store: [execution])
    monkeypatch.setattr(routing, 'outputs_by_node', lambda store: {
        dependency: {'fulltext_index_sha256': index_sha}
    })
    context = SimpleNamespace(store=SimpleNamespace(view=None), workspace=workspace)
    assert not _retry_parse_allowed(context, dependency)
    monkeypatch.setattr('edara.pdf_process.parser_fingerprint', lambda: 'e' * 64)
    assert _retry_parse_allowed(context, dependency)


def test_focus_retirement_preserves_invalidated_terminal_nodes():
    nodes = [
        {
            'node_id': 'coverage',
            'capability_id': 'evidence.coverage.inspect',
            'state': 'invalidated',
        },
        {
            'node_id': 'focus',
            'capability_id': 'literature.atom.focus',
            'state': 'verified',
        },
    ]
    preserved = _retire_plan_nodes(
        nodes,
        retire={'coverage', 'focus'},
        selected_capability='literature.atom.focus',
        retirable_capabilities=frozenset(),
    )
    assert preserved[0]['state'] == 'invalidated'
    assert preserved[1]['state'] == 'superseded'


def test_selected_source_is_atomic_and_resumes_without_reselection(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        shortlist(loop, policy)
        transport.choose_action = choose_one_source
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        batch = prepare_discovery_batch(store, turn, created_at=f.NOW)
        selected_ref = next(u.value for u in batch.updates if u.collection == 'atomization_requests')
        with pytest.raises(StateStoreError, match='atomically'):
            store.commit(store.head(), CommitBatch(batch.updates + (
                StateUpdate('discovery_requests', 'current', selected_ref),), reason=batch.reason))
        updates = list(batch.updates)
        i = next(i for i,u in enumerate(updates) if u.collection == 'atomization_requests')
        request = copy.deepcopy(store.read_object(updates[i].value))
        request['material_ids'] = ['unrelated-candidate']
        updates[i] = StateUpdate(updates[i].collection, updates[i].key, store.put_object('research_artifact', request))
        with pytest.raises(StateStoreError):
            store.commit(store.head(), CommitBatch(tuple(updates), reason=batch.reason))
        selected = turn_materials(store.view(), turn)
    with f.open_store(tmp_path) as store:
        loop, policy, transport, *_ = f.setup(store)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 0
        request = store.view().get('atomization_requests', turn['policy_decision']['add_nodes'][0]['node_id'])
        assert request['material_ids'] == selected
        loop.step(created_at=f.NOW, policy_model=policy)
        output = outputs_by_node(native_routing_context(store.view()).store)[turn['policy_decision']['add_nodes'][0]['node_id']]
        assert output['acquired_count'] == 1
        index = loop.registry.resolve(FULLTEXT_ACQUIRE_CAPABILITY).workspace.read_json(output['fulltext_index_sha256'])
        assert len(index['items']) == 1
        assert any(n['capability_id'] == PDF_PARSE_CAPABILITY and n['state'] == 'ready' for n in read_plan(store.view())['nodes'])
        assert store.verify()['verdict'] == 'passed'


def test_unavailable_source_keeps_failure_and_alternative_choices(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        shortlist(loop, policy)
        transport.choose_action = choose_one_source
        loop.step(created_at=f.NOW, policy_model=policy)
        def unavailable(**kwargs):
            error = SearchAPIError('rate_limited')
            error.category = 'rate_limited'
            error.http_status = 429
            error.retry_after = '30'
            error.phase = 'response_headers'
            raise error
        loop.registry.resolve(FULLTEXT_ACQUIRE_CAPABILITY).acquisition.fetch = unavailable
        loop.step(created_at=f.NOW, policy_model=policy)
        failed = [n for n in read_plan(store.view())['nodes'] if n['state'] == 'failed']
        assert len(failed) == 1 and failed[0]['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY
        choices = loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        sources = [m for m in loop.kernel.prepare_turn(plan=read_plan(store.view())).materials if m['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY]
        assert len(sources) > 1
        attempted = [m for m in sources if 'rate_limited' in m['description']]
        assert len(attempted) == 1
        assert 'prior_source_attempts' in attempted[0]['description']
        assert not any(a['capability_id'] == PDF_PARSE_CAPABILITY for a in choices)
        index_sha = next(a for a in failed if a['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY)
        output = outputs_by_node(native_routing_context(store.view()).store)[index_sha['node_id']]
        index = loop.registry.resolve(FULLTEXT_ACQUIRE_CAPABILITY).workspace.read_json(output['fulltext_index_sha256'])
        receipt = loop.registry.resolve(FULLTEXT_ACQUIRE_CAPABILITY).workspace.read_json(index['items'][0])
        assert receipt['schema_version'] == 'edara.fulltext-receipt/v2'
        assert receipt['attempts'][0]['reason_code'] == 'rate_limited'
        assert receipt['attempts'][0]['diagnostic'] == {
            'phase':'response_headers', 'http_status':429, 'retry_after':'30'}

        transport.choose_action = lambda view, default: next(a for a in view['legal_actions']
            if a['capability_id'] == QUERY_PLAN_CAPABILITY)
        before_plans = {ref for _, ref in store.view().references('research_artifacts')
                        if ref.object_schema == 'edara.literature-query-plan/v2'}
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        plans = [store.view().read_object(r) for _,r in store.view().references('research_artifacts')
                 if r.object_schema == 'edara.literature-query-plan/v2' and r not in before_plans]
        assert len(plans) == 1
        assert plans[0]['revision_source_sha256'] == output['fulltext_index_sha256']
        assert store.verify()['verdict'] == 'passed'


def test_rejected_atoms_allow_revision_without_discarding_source(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, ATOM_REVIEW_CAPABILITY)
        skill = loop.registry.resolve(ATOM_REVIEW_CAPABILITY)
        original = skill.reviewer.review_atoms
        def reject(atom_set):
            return [replace(batch, rows=[dict(i, verdict='rejected', reason_code='scope_not_supported')
                                         for i in batch.rows]) for batch in original(atom_set)]
        skill.reviewer.review_atoms = reject
        before = store.head()
        preserved = {k:r for k,r in store.view().references('plan_nodes')
                     if store.view().read_object(r)['node']['capability_id'] in {FULLTEXT_ACQUIRE_CAPABILITY, PDF_PARSE_CAPABILITY}}
        loop.step(created_at=f.NOW, policy_model=policy)
        options = loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        assert {PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY} <= {a['capability_id'] for a in options}
        assert not any(a['capability_id'] == ATOM_FOCUS_CAPABILITY for a in options)
        attempts = [store.view().read_object(r) for _,r in store.view().references('action_attempts')]
        rejected = next(a for a in attempts if a['action_type'] == ATOM_REVIEW_CAPABILITY)
        assert rejected['result']['state'] == 'rejected' and rejected['result']['failure_class'] == 'plan_error'
        assert all(store.view().reference('plan_nodes', k) == r for k,r in preserved.items())
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions'] if a['capability_id'] == ATOM_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert all(store.view().reference('plan_nodes', k) == r for k,r in preserved.items())
        assert store.view(before).state_ref == before
        assert store.verify()['verdict'] == 'passed'


def test_focus_keeps_other_accepted_atoms_as_context(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, ATOM_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions']
            if a['capability_id'] == ATOM_FOCUS_CAPABILITY and len(selected_materials(a)) == 1)
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        portfolios = [store.view().read_object(r) for _,r in store.view().references('research_artifacts')
                      if r.object_schema == 'edara.atom-focus-portfolio/v1']
        assert len(portfolios) == 1
        assert len(portfolios[0]['core']) == 1
        assert portfolios[0]['supporting'] or portfolios[0]['context']
        assert store.verify()['verdict'] == 'passed'


def test_evidence_query_uses_the_atom_set_bound_to_an_older_selected_focus(tmp_path):
    from edara.agent.research_capability_routing import latest_output

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        first_review_turn = advance(loop, policy, ATOM_REVIEW_CAPABILITY)
        first_review_node = first_review_turn['selected_action']['plan_node_id']
        loop.step(created_at=f.NOW, policy_model=policy)

        transport.choose_action = lambda view, default: next(
            action for action in view['legal_actions']
            if action['capability_id'] == ATOM_PLAN_CAPABILITY
        )
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = None
        advance(loop, policy, ATOM_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)

        def choose_first_focus(view, default):
            material = next(
                item for item in view['materials']
                if item['capability_id'] == ATOM_FOCUS_CAPABILITY
                and first_review_node in item['binding']['dependencies']
            )
            return next(
                action for action in view['legal_actions']
                if action['capability_id'] == ATOM_FOCUS_CAPABILITY
                and material['material_id'] in action.get('_material_ids', [])
            )

        transport.choose_action = choose_first_focus
        focus_turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert focus_turn['selected_action']['capability_id'] == ATOM_FOCUS_CAPABILITY
        assert first_review_node in focus_turn['policy_decision']['add_nodes'][0]['dependencies']
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = None
        evidence_turn = advance(loop, policy, EVIDENCE_QUERY_CAPABILITY)
        node_id = evidence_turn['selected_action']['plan_node_id']
        inputs = loop.kernel.prepare_native_invocation(
            view=store.view(), capability_id=EVIDENCE_QUERY_CAPABILITY,
            plan_node_id=node_id,
        ).inputs
        workspace = loop.registry.resolve(ATOM_FOCUS_CAPABILITY).workspace
        focus = workspace.read_json(inputs['focus_portfolio_sha256'])
        assert inputs['atom_set_sha256'] == focus['atom_set_sha256']
        assert inputs['atom_set_sha256'] != latest_output(
            native_routing_context(store.view()).store,
            'literature.atom.extract', 'atom_set_sha256',
        )
        loop.step(created_at=f.NOW, policy_model=policy)
        assert any(
            node['capability_id'] == EVIDENCE_QUERY_CAPABILITY and node['state'] == 'verified'
            for node in read_plan(store.view())['nodes']
        )
        assert store.verify()['verdict'] == 'passed'


def test_policy_section_selection_preserves_exact_source_chunks(tmp_path):
    from edara.agent.atomization_planning import section_id
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, PDF_PARSE_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions']
            if a['capability_id'] == PASSAGE_RANK_CAPABILITY and selected_materials(a))
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        chosen = turn_materials(store.view(), turn)
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        output = outputs_by_node(native_routing_context(store.view()).store)[turn['policy_decision']['add_nodes'][0]['node_id']]
        workspace = loop.registry.resolve(PASSAGE_RANK_CAPABILITY).workspace
        index = workspace.read_json(output['selection_index_sha256'])
        assert len(index['items']) == 1
        selection = workspace.read_json(index['items'][0])
        chunks = workspace.read_json(selection['chunk_index_sha256'])['chunks']
        expected = [c['chunk_id'] for c in chunks if section_id(selection['chunk_index_sha256'], c['section']) in chosen]
        assert sorted(selection['selected_chunk_ids']) == sorted(expected)
        assert expected
        assert store.verify()['verdict'] == 'passed'


def _choose_question_passage(view, default):
    return next(action for action in view['legal_actions']
                if action['capability_id'] == PASSAGE_RANK_CAPABILITY
                and not selected_materials(action))


def _complete_one_question_passage(loop, policy, transport):
    advance(loop, policy, PDF_PARSE_CAPABILITY)
    loop.step(created_at=f.NOW, policy_model=policy)
    transport.choose_action = _choose_question_passage
    loop.step(created_at=f.NOW, policy_model=policy)
    loop.step(created_at=f.NOW, policy_model=policy)


def test_completed_identical_passage_request_becomes_policy_feedback(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        _complete_one_question_passage(loop, policy, transport)
        before_nodes = [node for node in read_plan(store.view())['nodes']
                        if node['capability_id'] == PASSAGE_RANK_CAPABILITY]

        loop.step(created_at=f.NOW, policy_model=policy)

        feedback = [store.view().read_object(ref)
                    for _, ref in store.view().references('output_feedback')]
        assert feedback[-1]['role'] == 'policy'
        assert 'selection' in feedback[-1]['errors']
        assert pending_turn(store.view()) is None
        after_nodes = [node for node in read_plan(store.view())['nodes']
                       if node['capability_id'] == PASSAGE_RANK_CAPABILITY]
        assert after_nodes == before_nodes
        assert store.verify()['verdict'] == 'passed'


def test_completed_passage_binding_allows_changed_intent_and_other_materials(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        _complete_one_question_passage(loop, policy, transport)
        prepared = loop.kernel.prepare_turn(plan=read_plan(store.view()))
        passage_materials = [item for item in prepared.materials
                             if item['capability_id'] == PASSAGE_RANK_CAPABILITY]
        assert len(passage_materials) > 1
        assert any('already completed' in item['description'] for item in passage_materials)

        transport.intent_override = build_research_plan_intent(
            question='Read the same source for a distinct stability boundary',
            evidence_goals=['solver-specific assumptions'],
            priorities=['boundary conditions'],
            strategy='boundary_first',
            uncertainties=['transfer beyond deterministic solvers'],
        )
        before = sum(node['capability_id'] == PASSAGE_RANK_CAPABILITY
                     for node in read_plan(store.view())['nodes'])
        loop.step(created_at=f.NOW, policy_model=policy)
        after = sum(node['capability_id'] == PASSAGE_RANK_CAPABILITY
                    for node in read_plan(store.view())['nodes'])
        assert after == before + 1
        assert pending_turn(store.view()) is None
        assert store.verify()['verdict'] == 'passed'


def test_parse_failure_preserves_pdf_and_requires_explicit_retry(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, PDF_PARSE_CAPABILITY)
        parser = loop.registry.resolve(PDF_PARSE_CAPABILITY).parser
        original = parser.parse
        parser.parse = lambda path: dict(original(path), status='failed', document_text='', error_code='synthetic_parse_failure')
        loop.step(created_at=f.NOW, policy_model=policy)
        options = loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        assert any(a['capability_id'] == PDF_PARSE_CAPABILITY for a in options)
        assert not any(a['capability_id'] in {PASSAGE_RANK_CAPABILITY, ATOM_PLAN_CAPABILITY} for a in options)
        assert any(n['capability_id'] == FULLTEXT_ACQUIRE_CAPABILITY and n['state'] == 'verified'
                   for n in read_plan(store.view())['nodes'])
        parser.parse = original
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions'] if a['capability_id'] == PDF_PARSE_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert any(n['capability_id'] == PDF_PARSE_CAPABILITY and n['state'] == 'verified'
                   for n in read_plan(store.view())['nodes'])
        assert store.verify()['verdict'] == 'passed'


def install_journal_atom_reviewer(loop):
    import json
    class Reviewer:
        model = loop.model_ports[0]
        def review_atoms(self, atom_set):
            payload, receipt, usage = self.model.call(system='Independent synthetic atom review.', prompt=json.dumps(
                {'items':[dict(atom_id=a['atom_id'], verdict='accepted', reason_code='synthetic_source_checked')
                          for a in atom_set['atoms']]}))
            from edara.agent.research_list import single_batch
            return single_batch(payload['items'], receipt, usage)
    loop.registry.resolve(ATOM_REVIEW_CAPABILITY).reviewer = Reviewer()


def test_saved_atom_review_resumes_in_new_process_without_resend(tmp_path):
    import os
    import json
    import subprocess
    import sys
    from pathlib import Path
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _, _, reviews = f.setup(store, initialize=True)
        advance(loop, policy, ATOM_REVIEW_CAPABILITY)
        install_journal_atom_reviewer(loop)
        reviews.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert reviews.sends == 1
        calls = {k:store.view().read_object(r)['phase'] for k,r in store.view().references('model_calls')}
        assert 'received' in calls.values()
    code = '''
import json, sys
from pathlib import Path
import control_fixture as f
from test_agent_atomization_planning import install_journal_atom_reviewer
with f.open_store(Path(sys.argv[1])) as store:
    loop,policy,_,_,reviews=f.setup(store)
    install_journal_atom_reviewer(loop)
    loop.step(created_at=f.NOW,policy_model=policy)
    assert reviews.sends == 0
    assert store.verify()['verdict'] == 'passed'
    print(json.dumps({k:store.view().read_object(r)['phase'] for k,r in store.view().references('model_calls')}))
'''
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((
        str(Path(__file__).parents[1] / 'src'), str(Path(__file__).parent),
        os.environ.get('PYTHONPATH', ''))), PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-B', '-c', code, str(tmp_path)], env=env, check=True, capture_output=True, text=True)
    restored = json.loads(result.stdout)
    assert restored.keys() == calls.keys() and set(restored.values()) == {'committed'}


@pytest.mark.parametrize('capability', ['evidence.statement.extract', 'proposal.compose'])
@pytest.mark.parametrize('state', ['superseded', 'invalidated', 'failed', 'verified'])
@pytest.mark.parametrize('current', [True, False])
def test_retired_downstream_nodes_allow_current_atomization(capability, state, current):
    from edara.agent.atomization_planning import active_atomization
    from edara.agent.runtime import package_sources
    nodes = [dict(capability_id=SHORTLIST_VERIFY_CAPABILITY, state='verified'),
             dict(capability_id=capability, state=state)]
    plan = dict(nodes=nodes)
    original = copy.deepcopy(plan)
    sources = dict(package_sources(), unrelated_module='different')
    if not current:
        sources['agent/atomization_planning.py'] = '0' * 64
    source = SimpleNamespace(source_manifest={'package_sources': sources})
    assert active_atomization(plan, source=source) is (current and state in {'superseded', 'invalidated'})
    assert plan == original
    nodes.append(dict(capability_id=ATOM_FOCUS_CAPABILITY, state='verified'))
    assert not active_atomization(plan, source=source)


def test_reconsidered_shortlist_offers_fulltext_and_retains_historical_menu(tmp_path):
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.research_capability_routing import research_node, FullTextAtomizationCoordinator
    from edara.agent.runtime import package_sources
    from edara.agent.atomization_planning import choices

    from edara.agent.native_routing import NativeRoutingState
    class BoundSource(NativeRoutingState):
        def __init__(self, reader, sources):
            super().__init__(reader.view)
            self.sources = sources
        @property
        def source_manifest(self):
            return {'package_sources': self.sources}

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = f.setup(store, initialize=True)
        shortlist(loop, policy)
        context = native_routing_context(store.view())
        plan = copy.deepcopy(context.plan)
        plan['nodes'].append(research_node('evidence.statement.extract', [], 'old-failure', state='superseded'))
        sources = dict(package_sources(), unrelated_module='different')
        current = replace(context, plan=plan, store=BoundSource(context.store, sources))
        historical = replace(current, store=BoundSource(context.store,
            dict(sources, **{'agent/atomization_planning.py': '0' * 64})))
        def menu(ctx):
            return ResearchEvidenceAgentKernel(context=ctx).prepare_turn(plan=plan)
        old_menu = menu(historical)
        assert not choices(historical)
        prepared = menu(current)
        assert FULLTEXT_ACQUIRE_CAPABILITY in {a['capability_id'] for a in prepared.legal_actions}
        assert 'agent.control.reconsider_direction' not in {a['capability_id'] for a in prepared.legal_actions}
        assert menu(historical) == old_menu
        assert plan['nodes'][-1]['state'] == 'superseded'
        execution = dict(skill_invocation=dict(capability_id=FULLTEXT_ACQUIRE_CAPABILITY, plan_node_id='selected-fulltext'),
            skill_result=dict(outputs={'fulltext_index_sha256': 'a' * 64}))
        reduction = FullTextAtomizationCoordinator().reduce_execution(current, execution)
        assert len(reduction.continuations) == 1
        assert reduction.continuations[0]['capability_id'] == PDF_PARSE_CAPABILITY
        assert not store.view().references('subject_calls')


@pytest.mark.parametrize('source', ['current', 'prior_retired_outage_fix', 'frozen_continuation', 'prior_batch_cost_fix', 'older'])
def test_routing_guards_survive_unrelated_source_changes(monkeypatch, source):
    from edara.agent.discovery_planning import _retry_circuit_enabled
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.runtime import package_sources
    from edara.agent import run_control
    sources = dict(package_sources(), unrelated_module='different')
    if source == 'prior_retired_outage_fix':
        sources['agent/discovery_planning.py'] = '0c9c81d14b497d563e2b48bee73297c2bb4978af787902c8b51de426cf453455'
    elif source == 'frozen_continuation':
        sources['agent/discovery_planning.py'] = 'f03132b299ff0d690a5f12e8e4f5ddc3f0197a20c223a941aa261c3dd8210c3f'
    elif source == 'prior_batch_cost_fix':
        sources['agent/run_control.py'] = 'cf379ed480e9975c99726d299ce32ea667cdee457adfe2da34d6207ff02fa957'
    elif source == 'older':
        sources['agent/discovery_planning.py'] = sources['agent/run_control.py'] = '0' * 64
    context = SimpleNamespace(store=SimpleNamespace(source_manifest={'package_sources': sources}, view=object()))
    def missing(view):
        raise run_control.CompletionMaterialsUnavailable('No active evidence graph')
    monkeypatch.setattr(run_control, 'completion_materials', missing)
    assert _retry_circuit_enabled(context) is (source != 'older')
    assert ResearchEvidenceAgentKernel(context=context)._completion_materials_ready({}) is (source == 'older')
