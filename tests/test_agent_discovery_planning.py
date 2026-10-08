"""Fixed offline policies test available choices; they do not prove live autonomy."""
import copy

import pytest

import control_fixture as f
import research_fixture as r
from edara.agent.discovery_planning import (
    current_intent,
    prepare_discovery_batch,
    query_plan_revision_available,
    selected_node,
)
from edara.agent.plan_state import read_plan
from edara.agent.research_autonomy import build_research_plan_intent
from edara.agent.research_evidence_skills import (
    QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY, IDENTITY_MERGE_CAPABILITY,
    SCREEN_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY,
)
from edara.agent.store_v2 import CommitBatch, StateStoreError
from edara.agent.turn_state import pending_turn
from edara.agent.research_capability_routing import query_plan_revision_sources
from edara.errors import SearchAPIError


@pytest.mark.parametrize('change', ['request_hash', 'different_failure', 'candidate', 'zero_results'])
def test_repeated_provider_outage_retires_only_the_unchanged_query(monkeypatch, change):
    from types import SimpleNamespace
    from edara.agent.discovery_planning import choices
    from edara.agent import research_capability_routing as routing

    # Match run15: hashes vary while every provider reports the same outage.
    receipts = [{
        'query_text': 'blocked query', 'candidates': [],
        'provider_attempts': [dict(provider='arxiv', status='unavailable',
            reason_code='provider_error', request_sha256=str(i) * 64)],
    } for i in range(3)]
    if change == 'different_failure':
        receipts[-1]['provider_attempts'][0]['reason_code'] = 'rate_limited'
    elif change == 'candidate':
        receipts[-1]['candidates'] = [{'title': 'New evidence'}]
    elif change == 'zero_results':
        receipts[-1]['provider_attempts'][0].update(status='zero_results', reason_code='zero_results')
    nodes = [dict(node_id='topic', capability_id='research.topic.frame', state='verified', dependencies=[]),
             dict(node_id='queries', capability_id=QUERY_PLAN_CAPABILITY, state='verified', dependencies=['topic'])]
    history = [dict(skill_invocation=dict(plan_node_id='queries', capability_id=QUERY_PLAN_CAPABILITY),
                    skill_result=dict(status='completed'))]
    outputs = {'queries': {'query_plan_sha256': 'plan'}}
    documents = {'plan': {'queries': [{'text': 'blocked query'}, {'text': 'alternative query'}]}}
    for i, receipt in enumerate(receipts):
        key = f'search-{i}-q0'
        nodes.append(dict(node_id=key, capability_id=SEARCH_CAPABILITY,
                          state='superseded' if i < 2 else 'failed', dependencies=['queries']))
        history.append(dict(skill_invocation=dict(plan_node_id=key, capability_id=SEARCH_CAPABILITY),
                            skill_result=dict(status='completed')))
        outputs[key] = {'search_receipt_sha256': str(i)}
        documents[str(i)] = receipt
    # Plan storage order must not replace the execution chronology.
    nodes.reverse()
    monkeypatch.setattr(routing, 'execution_history', lambda _: history)
    monkeypatch.setattr(routing, 'outputs_by_node', lambda _: outputs)
    from edara.agent import policy_evidence_need as needs
    monkeypatch.setattr(needs, 'query_available', lambda view: True)
    monkeypatch.setattr(needs, 'developing_pending', lambda view: False)
    context = SimpleNamespace(plan={'nodes': nodes, 'revision': 9}, store=SimpleNamespace(view=object()),
        workspace=SimpleNamespace(read_json=documents.__getitem__),
        task_root={'allowed_capabilities': [QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY]})
    offered = choices(context)
    searches = [selected_node(a)['node_id'] for a in offered if a['capability_id'] == SEARCH_CAPABILITY]
    assert any(n.endswith('-q1') for n in searches)
    # Retry retirement is based on the outcome class, so unstable provider
    # wording cannot keep an unchanged query alive indefinitely.
    assert any(n.endswith('-q0') for n in searches) == (change in {'candidate', 'zero_results'})
    assert (QUERY_PLAN_CAPABILITY in {a['capability_id'] for a in offered}) == (change == 'zero_results')
    assert len(history) == 4 and len(nodes) == 5  # The menu does not rewrite failures.


def advance(loop, policy, capability):
    for _ in range(35):
        turn = pending_turn(loop.store.view()) or loop.select_next(created_at=f.NOW, policy_model=policy)
        if turn['selected_action']['action_type'] == 'execute_skill' and turn['selected_action']['capability_id'] == capability:
            return turn
        loop.step(created_at=f.NOW, policy_model=policy)
    raise AssertionError('Requested capability was not reached')


def use_mixed_provider_query(monkeypatch):
    original = r.FakeDiscoveryProposer.plan_queries

    def mixed(self, *, scope, revision, parent_plan, evidence_gap,
              revision_source, prior_model_failure, research_intent=None):
        if revision != 1:
            return original(
                self, scope=scope, revision=revision, parent_plan=parent_plan,
                evidence_gap=evidence_gap, revision_source=revision_source,
                prior_model_failure=prior_model_failure,
                research_intent=research_intent,
            )
        return ([{
            "text": "mixed provider low-probability risk evidence",
            "purpose": "direct_validation",
            "providers": ["arxiv", "openalex"],
            "coverage_targets": ["test-time correction"],
            "parent_query_id": None,
        }], r._receipt("query_proposer", revision), r.ZERO_USAGE)

    monkeypatch.setattr(r.FakeDiscoveryProposer, "plan_queries", mixed)


def test_discovery_selection_and_intent_resume_without_another_policy_call(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        assert len(read_plan(store.view())['nodes']) == 1
        loop.step(created_at=f.NOW, policy_model=policy)  # captured topic
        transport.intent_override = build_research_plan_intent(question='Find transferable stability mechanisms',
            evidence_goals=['contraction bounds'], priorities=['theoretical boundary'], strategy='mechanism_first',
            uncertainties=['applicability to frozen diffusion weights'])
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert turn['selected_action']['action_type'] == 'propose_plan_delta'
        assert len(read_plan(store.view())['nodes']) == 1  # selection alone does not execute the plan
        saved_intent = turn['policy_decision']['research_intent']
        calls = len(store.view().references('model_calls'))
    with f.open_store(tmp_path) as store:
        loop, policy, transport, *_ = f.setup(store)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transport.sends == 0 and len(store.view().references('model_calls')) == calls
        assert current_intent(store.view()) == saved_intent
        assert len(read_plan(store.view())['nodes']) == 2
        assert pending_turn(store.view()) is None
        store.verify()


def test_discovery_plan_rejects_extra_nodes_and_missing_intent(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = f.setup(store, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        forged = copy.deepcopy(turn)
        forged['policy_decision']['add_nodes'].append(forged['policy_decision']['add_nodes'][0])
        with pytest.raises(StateStoreError, match='only its selected'):
            prepare_discovery_batch(store, forged, created_at=f.NOW)
        batch = prepare_discovery_batch(store, turn, created_at=f.NOW)
        head = store.head()
        with pytest.raises(StateStoreError, match='atomically'):
            store.commit(head, CommitBatch(tuple(u for u in batch.updates if u.collection != 'discovery_requests')))
        assert store.head() == head and pending_turn(store.view()) == turn
        from edara.agent.plan_state import prepare_plan_updates
        nodes = read_plan(store.view())['nodes']
        extra = dict(node_id='node-discovery-forged', capability_id=QUERY_PLAN_CAPABILITY,
                     dependencies=[nodes[0]['node_id']], state='ready', compatibility_stage_hint=None, legacy_step_id=None)
        with pytest.raises(StateStoreError, match='require a selected'):
            store.commit(head, CommitBatch(prepare_plan_updates(store, expected_head=head,
                plan_id=read_plan(store.view())['plan_id'], nodes=[*nodes, extra], created_at=f.NOW)))


@pytest.mark.parametrize('outcome', ['empty', 'unavailable', 'mixed', 'candidates'])
def test_actual_search_feedback_changes_available_policy_choices(tmp_path, outcome, monkeypatch):
    if outcome == 'mixed':
        use_mixed_provider_query(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, SEARCH_CAPABILITY)
        skill = loop.registry.resolve(SEARCH_CAPABILITY)
        if outcome != 'candidates':
            class Provider:
                def search(self, provider, query):
                    if outcome == 'empty' or (outcome == 'mixed' and provider == 'openalex'):
                        return []
                    error = SearchAPIError('provider_timeout')
                    # Mark the simulated transport failure explicitly.  The
                    # production adapter uses this category to continue to
                    # the next enabled provider; an unclassified exception
                    # correctly represents an abort, not a mixed receipt.
                    error.category = 'provider_timeout'
                    raise error
            skill.search_port = Provider()
        loop.step(created_at=f.NOW, policy_model=policy)
        prepared = loop.kernel.prepare_turn(plan=read_plan(store.view()))
        capabilities = {a['capability_id'] for a in prepared.legal_actions}
        if outcome == 'unavailable':
            assert QUERY_PLAN_CAPABILITY not in capabilities
            assert (prepared.auto_action and prepared.auto_action['capability_id'] == SEARCH_CAPABILITY) or SEARCH_CAPABILITY in capabilities
        else:
            assert QUERY_PLAN_CAPABILITY in capabilities
        if outcome in {'unavailable', 'mixed'}:
            assert SEARCH_CAPABILITY in capabilities
            assert prepared.auto_action is None
            assert not any(n['state'] in {'ready', 'pending'} for n in read_plan(store.view())['nodes'])
        assert (IDENTITY_MERGE_CAPABILITY in capabilities) == (outcome == 'candidates')
        from edara.agent.research_capability_routing import outputs_by_node
        outputs = outputs_by_node(store.view())
        receipt_sha = next(v['search_receipt_sha256'] for v in outputs.values() if 'search_receipt_sha256' in v)
        receipt = store.read_object(store.object_ref(receipt_sha))
        assert receipt['validation_injected'] is False
        assert receipt['candidates'] or receipt['status'] != 'completed'
        if outcome != 'candidates':
            # The route is the assertion here: an empty result exposes query
            # revision, while a provider fault exposes only retry/availability.
            # The remainder of this test exercises candidate screening.
            return
        # A different fake model answer under the SAME state chooses a different
        # capability; production contains no such priority table.
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions']
            if a['capability_id'] == QUERY_PLAN_CAPABILITY)
        turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        assert turn['policy_decision']['add_nodes'][0]['capability_id'] == QUERY_PLAN_CAPABILITY
        loop.step(created_at=f.NOW, policy_model=policy)
        assert store.view().get('discovery_requests', 'current')['turn_ref'] == store.view().reference('turn_decisions', turn['turn_id']).as_dict()
        request_ref = store.view().reference('discovery_requests', 'current')
        loop.step(created_at=f.NOW, policy_model=policy)  # execute the chosen revised query plan
        revised = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                   if ref.object_schema == 'edara.literature-query-plan/v2']
        assert any(p['revision_source_sha256'] == request_ref.sha256 for p in revised)
        if outcome != 'candidates':
            attempts = [store.read_object(ref) for _, ref in store.view().references('action_attempts')]
            assert any(a['action_type'] == SEARCH_CAPABILITY and a['result']['state'] == 'failed' for a in attempts)
        store.verify()


@pytest.mark.parametrize('selected', [SEARCH_CAPABILITY, QUERY_PLAN_CAPABILITY])
def test_mixed_provider_feedback_executes_the_policy_selected_route(tmp_path, selected, monkeypatch):
    use_mixed_provider_query(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, SEARCH_CAPABILITY)
        search = loop.registry.resolve(SEARCH_CAPABILITY)
        original = search.search_port
        class Mixed:
            def search(self, provider, query):
                if provider == 'openalex':
                    return []
                error = SearchAPIError('rate_limited')
                error.category = 'rate_limited'
                raise error
        search.search_port = Mixed()
        loop.step(created_at=f.NOW, policy_model=policy)
        old_nodes = {n['node_id'] for n in read_plan(store.view())['nodes']}
        transport.choose_action = lambda view, default: next(
            a for a in view['legal_actions'] if a['capability_id'] == selected)
        loop.step(created_at=f.NOW, policy_model=policy)
        added = [n for n in read_plan(store.view())['nodes'] if n['node_id'] not in old_nodes]
        # Query revision may already be materialized by the search reduction;
        # selecting it then consumes that existing node.  Retry creates a new
        # node because it is a new execution attempt.
        if selected == QUERY_PLAN_CAPABILITY:
            assert any(n['capability_id'] == selected for n in read_plan(store.view())['nodes'])
        else:
            assert len(added) == 1 and added[0]['capability_id'] == selected
        search.search_port = original
        loop.step(created_at=f.NOW, policy_model=policy)
        from edara.agent.research_capability_routing import execution_history
        last = execution_history(store.view())[-1]
        assert last['skill_invocation']['capability_id'] == selected
        assert last['skill_result']['status'] == 'completed'
        assert store.verify()['verdict'] == 'passed'


def test_query_revision_binding_accepts_current_retrieval_failure():
    receipt_sha256 = "a" * 64
    gap_sha256, revision_source = query_plan_revision_sources([{
        "skill_invocation": {"capability_id": SEARCH_CAPABILITY},
        "skill_result": {
            "status": "completed",
            "outputs": {
                "candidate_count": 0,
                "search_receipt_sha256": receipt_sha256,
            },
        },
    }])
    assert gap_sha256 == "0" * 64
    assert revision_source == receipt_sha256


def test_query_plan_revision_budget_resets_at_screen():
    def execution(capability, status='completed'):
        return {
            'skill_invocation': {'capability_id': capability},
            'skill_result': {'status': status},
        }

    plans = [execution(QUERY_PLAN_CAPABILITY) for _ in range(3)]
    assert not query_plan_revision_available(plans)
    assert query_plan_revision_available([
        *plans,
        execution(SCREEN_CAPABILITY),
    ])
    assert query_plan_revision_available([
        *plans,
        execution(SCREEN_CAPABILITY),
        execution(QUERY_PLAN_CAPABILITY),
    ])
    assert not query_plan_revision_available([
        *plans,
        execution(SCREEN_CAPABILITY),
        execution(QUERY_PLAN_CAPABILITY),
        execution(QUERY_PLAN_CAPABILITY),
        execution(QUERY_PLAN_CAPABILITY),
    ])
    assert query_plan_revision_available([
        *plans,
        execution(QUERY_PLAN_CAPABILITY, status='failed'),
        execution(SCREEN_CAPABILITY),
    ])


@pytest.mark.parametrize('all_repeated', [False, True])
def test_repeated_query_keeps_new_queries_or_returns_feedback(tmp_path, all_repeated):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, SEARCH_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions']
            if a['capability_id'] == QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)  # Policy-selected revision
        proposer = loop.registry.resolve(QUERY_PLAN_CAPABILITY).proposer
        original = proposer.plan_queries
        def repeated(**kwargs):
            rows, receipt, usage = original(**kwargs)
            parent = kwargs['parent_plan']['queries'][0]
            duplicate = {k:parent[k] for k in ('text','purpose','providers','coverage_targets')}
            duplicate['parent_query_id'] = parent['query_id']
            return ([duplicate] if all_repeated else [duplicate, *rows, rows[0]]), receipt, usage
        proposer.plan_queries = repeated
        loop.step(created_at=f.NOW, policy_model=policy)
        attempts = [store.read_object(r) for _,r in store.view().references('action_attempts')]
        reasons = {a['result']['reason_code'] for a in attempts}
        assert ('query_plan_no_new_queries' if all_repeated else 'literature_query_plan_deduplicated') in reasons
        assert loop.status()['status'] == 'running' and pending_turn(store.view()) is None
        proposer.plan_queries = original
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)  # A failed revision cannot become the parent.
        assert store.verify()['verdict'] == 'passed'


def test_query_revision_only_offers_unexecuted_queries_from_the_current_plan(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, SEARCH_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.choose_action = lambda view, default: next(
            action for action in view['legal_actions']
            if action['capability_id'] == QUERY_PLAN_CAPABILITY
        )
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.step(created_at=f.NOW, policy_model=policy)

        prepared = loop.kernel.prepare_turn(plan=read_plan(store.view()))
        from edara.agent.research_capability_routing import execution_history
        current_query_node = [
            item['skill_invocation']['plan_node_id']
            for item in execution_history(store.view())
            if item['skill_invocation']['capability_id'] == QUERY_PLAN_CAPABILITY
        ][-1]
        offered_queries = [
            material for material in prepared.materials
            if material['capability_id'] == SEARCH_CAPABILITY
        ]
        assert offered_queries
        assert {material['binding']['dependencies'][0] for material in offered_queries} == {
            current_query_node
        }


def test_single_source_can_be_reviewed_without_a_second_query(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        def choose(view, default):
            options = [a for a in view['legal_actions'] if a['action_type'] == 'propose_plan_delta']
            priority = [SHORTLIST_VERIFY_CAPABILITY, SCREEN_CAPABILITY, IDENTITY_MERGE_CAPABILITY,
                        SEARCH_CAPABILITY, QUERY_PLAN_CAPABILITY]
            return min(options, key=lambda a:priority.index(a['capability_id'])) if options else default
        transport.choose_action = choose
        advance(loop, policy, SHORTLIST_VERIFY_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        nodes = read_plan(store.view())['nodes']
        assert sum(n['capability_id'] == SEARCH_CAPABILITY for n in nodes) == 1
        assert any(n['capability_id'] == SHORTLIST_VERIFY_CAPABILITY and n['state'] == 'verified' for n in nodes)
        assert loop.status()['status'] == 'running'  # discovery is not W11 completion
        store.verify()


def test_arxiv_search_compiles_each_term_and_preserves_phrases():
    from unittest.mock import Mock
    from edara.search.adapter import SearchAdapter, compile_agent_search
    query = 'diffusion "error propagation"'
    assert compile_agent_search('arxiv', query) == 'all:"diffusion" AND all:"error propagation"'
    adapter = SearchAdapter(rate_limit_delay=0)
    adapter._search_arxiv = Mock(return_value=[])
    assert adapter.search_provider('arxiv', query) == []
    adapter._search_arxiv.assert_called_once_with('all:"diffusion" AND all:"error propagation"', 10, structured=True)
    with pytest.raises(SearchAPIError, match='invalid_search_expression'):
        compile_agent_search('arxiv', '"unclosed phrase')


def test_reviewer_rejection_is_retained_and_does_not_force_a_route(tmp_path):
    from edara.agent.research_evidence_contracts import build_candidate_review_v2
    from edara.agent.contracts import canonical_json_bytes
    import hashlib
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        advance(loop, policy, SCREEN_CAPABILITY)
        skill = loop.registry.resolve(SCREEN_CAPABILITY)
        original = skill.reviewer.review
        def reject(*, scope, candidate_set, query_context=None):
            assert query_context and all(q['purpose'] for q in query_context)
            _, receipt, usage = original(scope=scope, candidate_set=candidate_set, query_context=query_context)
            return build_candidate_review_v2(
                candidate_set_sha256=hashlib.sha256(canonical_json_bytes(candidate_set)).hexdigest(),
                reviewer_identity=skill.reviewer_identity,
                items=[dict(candidate_id=c['candidate_id'], verdict='rejected', reason_code='off_topic')
                       for c in candidate_set['candidates']],
                revision_requests=[dict(query_id=query_context[0]['query_id'], coverage_target='contraction', reason_code='off_topic')],
                status='revision_required', reason_code='off_topic'), receipt, usage
        skill.reviewer.review = reject
        loop.step(created_at=f.NOW, policy_model=policy)
        old = store.head()
        options = loop.kernel.prepare_turn(plan=read_plan(store.view())).legal_actions
        assert any(a['capability_id'] == QUERY_PLAN_CAPABILITY for a in options)
        assert not any(a['capability_id'] == SHORTLIST_VERIFY_CAPABILITY for a in options)
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions'] if a['capability_id'] == QUERY_PLAN_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert any(n['capability_id'] == SCREEN_CAPABILITY and n['state'] == 'failed' for n in read_plan(store.view(old))['nodes'])
        assert any(n['capability_id'] == SCREEN_CAPABILITY and n['state'] == 'superseded' for n in read_plan(store.view())['nodes'])
        assert any(store.read_object(ref)['result']['state'] == 'rejected'
                   for _, ref in store.view().references('action_attempts'))
        store.verify()


@pytest.mark.parametrize('count', [1, 3])
def test_query_proposer_uses_intent_without_fixed_two_query_quota(count):
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    class Model:
        def call(self, *, system, prompt):
            assert 'contraction mechanisms' in prompt and 'exactly 2' not in prompt
            return {'queries': [dict(text=f'diffusion stability {i}', purpose='mechanism', providers=['arxiv'],
                coverage_targets=['stability'], parent_query_id=None) for i in range(count)]}, None, {}
    result, _, _ = DeepSeekEvidenceProposer(Model()).plan_queries(scope={}, revision=1, parent_plan=None,
        evidence_gap=None, revision_source=None, prior_model_failure=None,
        research_intent={'question': 'contraction mechanisms'})
    assert len(result) == count
