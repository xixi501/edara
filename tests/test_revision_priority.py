"""Explicit revision ordering uses real offline state transitions, never live providers."""
import copy
from types import SimpleNamespace

import pytest
import native_proposal_fixture as f

from edara.agent.execution_state import read_skill_executions
from edara.agent.native_routing import native_routing_context
from edara.agent.plan_state import read_plan
from edara.agent.research_history import execution_provenance
from edara.agent.research_kernel import ResearchEvidenceAgentKernel
from edara.agent.research_revision import apply, preview, prioritized_request
from edara.agent.turn_state import pending_turn

QUERY = 'literature.query.plan'
SEARCH = 'literature.search'


def queued_search(store):
    loop, policy, transports = f.setup(store, initialize=True)
    for _ in range(16):
        queued = [n for n in read_plan(store.view())['nodes']
                  if n['state'] == 'ready' and n['capability_id'] == SEARCH]
        if queued and pending_turn(store.view()) is None:
            break
        loop.step(created_at=f.NOW, policy_model=policy)
    else:
        raise AssertionError(loop.status())
    loop.pause(created_at=f.NOW, reason_code='user_paused')
    producer = next(r for r in execution_provenance(store.view())
                    if r['capability_id'] == QUERY and r['applicability'] == 'verified')
    target = producer['output_bindings']['query_plan_sha256']
    report = preview(store.view(), target, 'Clarify the original question without changing its scope.')
    old_artifacts = list(store.view().references('research_artifacts'))
    submitted = apply(store, expected=store.head(), target=target,
                      instructions=report['instructions'], created_at=f.NOW)
    assert list(store.view().references('research_artifacts')) == old_artifacts
    assert next(n for n in read_plan(store.view())['nodes'] if n['node_id'] == queued[0]['node_id'])['state'] == 'ready'
    return loop, policy, transports, queued[0], submitted['request']


def search_calls(loop):
    return loop.registry.resolve(SEARCH).search_port.calls


@pytest.mark.parametrize('changed', [False, True])
def test_explicit_revision_precedes_queued_search_and_preserves_history(tmp_path, monkeypatch, changed):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _, old, request = queued_search(store)
        fixed = store.head()
        before = list(store.view().references('executions'))
        context = native_routing_context(store.view())
        assert prioritized_request(context, context.plan)['held_nodes'] == [old['node_id']]
        prepared = ResearchEvidenceAgentKernel(context).prepare_revision_turn(context.plan)
        assert QUERY in {a['capability_id'] for a in prepared.legal_actions}
        assert SEARCH not in {a['capability_id'] for a in prepared.legal_actions}
        original = loop.registry.resolve(QUERY).proposer.plan_queries
        if changed:
            def revise(**kw):
                queries, receipt, usage = original(**kw)
                queries[0]['text'] += ' independent aggregation comparison'
                return queries, receipt, usage
            monkeypatch.setattr(loop.registry.resolve(QUERY).proposer, 'plan_queries', revise)
        loop.resume(created_at=f.NOW)
        for _ in range(10):
            assert not search_calls(loop)
            loop.step(created_at=f.NOW, policy_model=policy)
            outcome = store.view().get('revision_outcomes', request['request_id'])
            if outcome is not None:
                break
        else:
            raise AssertionError(loop.status())
        assert bool(outcome['replacements']) == changed
        assert not search_calls(loop)
        assert next(n for n in read_plan(store.view())['nodes']
                    if n['node_id'] == old['node_id'])['state'] == 'invalidated'
        assert list(store.view(fixed).references('executions')) == before
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_priority_pause_does_not_execute_or_retire_queued_search(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _, old, _ = queued_search(store)
        policy.transport.pause_next = True
        loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused'
        assert not search_calls(loop)
        assert next(n for n in read_plan(store.view())['nodes']
                    if n['node_id'] == old['node_id'])['state'] == 'ready'


@pytest.mark.parametrize('case', ['unrelated', 'invalid_target', 'pending_turn'])
def test_priority_is_scoped_to_valid_unexecuted_descendants(tmp_path, monkeypatch, case):
    from edara.agent import research_revision, turn_state, plan_state
    from edara.agent.store_v2 import StateStoreError
    with f.open_store(tmp_path, create=True) as store:
        _, _, _, _, _ = queued_search(store)
        context = native_routing_context(store.view())
        plan = copy.deepcopy(context.plan)
        if case == 'unrelated':
            plan['nodes'].append(dict(node_id='unrelated', capability_id=QUERY,
                                      dependencies=[], state='ready'))
            monkeypatch.setattr(plan_state, 'read_plan', lambda _: plan)
        elif case == 'invalid_target':
            def invalid(*args, **kwargs):
                raise StateStoreError('Target inputs are no longer current.')
            monkeypatch.setattr(research_revision, 'preview', invalid)
        else:
            monkeypatch.setattr(turn_state, 'pending_turn', lambda _: {'selected': 'already prepared'})
        assert prioritized_request(context, plan) is None


@pytest.mark.parametrize('version,admission,priority', [
    ('old', False, False),
    ('8151e1f912b0c73fbc361b3fee933eb9034f62fe3dc644bdfadfaddb64e804a0', True, False),
    ('current', True, True),
    ('79e2525b28c146a820cd64cc1bab9fc445c6237306620e2cb961b7e8490858d9', True, True),
])
def test_frozen_kernel_versions_preserve_admission_and_priority(version, admission, priority):
    from edara.agent.runtime import package_sources
    version = package_sources()['agent/research_kernel.py'] if version == 'current' else version
    context = SimpleNamespace(store=SimpleNamespace(source_manifest={
        'package_sources': {'agent/research_kernel.py': version}}))
    kernel = ResearchEvidenceAgentKernel(context)
    assert kernel._scoped_evidence_admission() == admission
    assert kernel._prioritized_revision_enabled() == priority



@pytest.mark.parametrize('failures,repair_available', [(1, True), (3, True), (1, False)])
def test_failed_revision_repairs_or_pauses_without_old_search(tmp_path, monkeypatch, failures, repair_available):
    from edara.agent.model_transport import NativeResearchJSONModel
    from edara.agent.research_model_ports import DeepSeekEvidenceProposer
    from edara.agent.research_revision import pending_requests
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports, old, request = queued_search(store)
        skill = loop.registry.resolve(QUERY)
        original = skill.proposer.plan_queries
        transport = f.ProposalTransport(store, transports[0].delegate)
        answers = []
        monkeypatch.setattr(transport, 'response', lambda _: {} if transport.sends < failures else {'queries': answers})
        model = NativeResearchJSONModel(transport, role='proposer', context_factory=f.context_factory,
            parameters={'max_tokens':4096, 'temperature':0, 'json_mode':True,
                        'request_options':{}, 'response_format_json':True})
        port = DeepSeekEvidenceProposer(model)
        def plan_queries(**kw):
            queries, _, _ = original(**kw)
            answers[:] = queries
            return port.plan_queries(**kw)
        monkeypatch.setattr(skill.proposer, 'plan_queries', plan_queries)
        loop.model_ports += (model,)
        if not repair_available:
            from edara.agent import output_feedback
            monkeypatch.setattr(output_feedback, 'repair_choices', lambda _: [])
        loop.resume(created_at=f.NOW)
        for _ in range(24):
            loop.step(created_at=f.NOW, policy_model=policy)
            assert not search_calls(loop)
            if store.view().get('revision_outcomes', request['request_id']) or loop.status()['status'] == 'paused':
                break
        else:
            raise AssertionError(loop.status())
        feedback = [store.view().read_object(ref) for _, ref in store.view().references('output_feedback')]
        assert len(feedback) == failures
        assert transport.sends == (failures + 1 if failures == 1 and repair_available else failures)
        if failures == 1 and repair_available:
            assert store.view().get('revision_outcomes', request['request_id'])
        else:
            assert loop.status()['status'] == 'paused'
            assert pending_requests(store.view())
            assert next(n for n in read_plan(store.view())['nodes'] if n['node_id'] == old['node_id'])['state'] == 'ready'
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'
