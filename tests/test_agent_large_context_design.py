import json
import time
import pytest

import context_design_fixture as fixture
from edara.agent.context_management import pending_plans, summaries
from edara.agent.execution_state import read_skill_executions
from edara.agent.native_proposal_state import derive_proposal_completion
from edara.agent.research_history import history_report


@pytest.mark.parametrize('topic,large', [('risk', False), ('risk', True), ('concentration', True)])
def test_policy_preserves_whole_goal_through_bounded_reading(tmp_path, monkeypatch, record_property, topic, large):
    with fixture.api.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports, observed = fixture.setup(store, monkeypatch, topic=topic, large=large)
        try:
            started = time.perf_counter()
            status = loop.run(clock=lambda: fixture.api.NOW, policy_model=policy)
            record_property('policy_seconds', time.perf_counter() - started)
            capabilities = [row['skill_invocation']['capability_id'] for row in read_skill_executions(store.view())]
            assert status['status'] == 'completed', dict(status=status, capabilities=capabilities[-10:],
                plans=[(p['capability_id'], p['budget']['input_limit']) for _, _, p in pending_plans(store.view())])
            assert capabilities[0] == 'research.topic.frame'
            assert 'proposal.design.revise' in capabilities
            assert transports[1].delegate.design_calls == 2
            assert observed['whole_reviews'][0]['coverage']['unresolved_ids']
            assert observed['whole_reviews'][0]['issues']
            assert not observed['whole_reviews'][1]['coverage']['unresolved_ids']
            assert derive_proposal_completion(store.view())['verdict'] == 'proposal_design_completed'
            assert not subject.calls
            assert not any(cap.startswith(('subject.', 'analysis.', 'paper.')) for cap in capabilities)
            if large:
                assert observed['list_truncated']
                routes = [store.read_object(ref)['selected_action']['capability_id']
                          for _, ref in store.view().references('turn_decisions')]
                assert 'context.split' in routes and routes.count('context.continue_batch') >= 2
                for _, ref in store.view().references('context_plans'):
                    plan = store.read_object(ref)
                    assert plan['research_goal'][0]['text'] == fixture.GOALS[topic][1]
                    if plan['capability_id'].startswith('proposal.'):
                        assert summaries(store.view(), ref)
                assert all(row['resolved'] for row in history_report(store)['context_management'])
            if large and topic == 'risk':
                # Proposal evidence is now carried by the complete direct
                # projection; statement/quote summaries must not be injected
                # a second time through retrieval. The adverse replication
                # still has to reach the joint review.
                assert any(fixture.FACTS[topic][2] in json.dumps(row)
                           for row in observed['whole_reviews'])
            if observed['summaries']:
                assert any(row['missing'] for row in observed['reviews'])
                negative_reviews = [row for row in observed['reviews']
                    if fixture.FACTS[topic][2] in row['prompt']['source']]
                assert any(row['missing'] for row in negative_reviews)
                assert any(not row['missing'] for row in negative_reviews)
                assert any(fixture.FACTS[topic][2] in json.dumps(prompt) for prompt in observed['synthesis'])
            from edara.agent.store_v2 import ObjectRef
            requests = [store.read_object(ObjectRef.parse(store.read_object(ref)['request_ref']))
                        for _, ref in store.view().references('model_calls')]
            units = [store.read_object(ObjectRef.parse(request['context_ref']))['token_count']
                     for request in requests if request.get('context_ref') is not None]
            record_property('journal_calls', len(requests))
            record_property('max_request_units', max(units, default=0))
            record_property('summary_attempts', len(observed['summaries']))
            record_property('summary_reviews', len(observed['reviews']))
            started = time.perf_counter()
            assert store.verify()['verdict'] == 'passed'
            record_property('full_audit_seconds', time.perf_counter() - started)
        finally:
            loop.research_context.close()
