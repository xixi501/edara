"""Native fixed-task execution with saved raw replies and the ordinary science Gate."""
from copy import deepcopy
import json
import pytest


@pytest.mark.parametrize('fail_second', [False, True])
def test_native_fixed_tasks_keep_normalized_sources_and_select_second(tmp_path, monkeypatch, fail_second):
    import test_response_recovery_native as recovery_fixture
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    monkeypatch.setattr(recovery_fixture, 'exercise_response_recovery',
        lambda *args: exercise_fixed_tasks(*args, fail_second=fail_second))
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, response_recovery=True)


def exercise_fixed_tasks(store, loop, policy, transports, install, author, review, tmp_path, monkeypatch, *, fail_second=False):
    import native_proposal_fixture as f
    from test_agent_native_proposal import advance_to
    from test_proposal_conditions import comparison_fields
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.context_management import pending_plans
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.model_transport import JournalModelTransport
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.proposal_response_protocol import ASSESSMENT
    from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.store_v2 import ObjectRef
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy, load_network_policy

    ensure_implementation_binding(store, sources={'agent/proposal_response_protocol.py': 'b'*64},
        skill_specs=[loop.registry._skills[key].skill_spec for key in sorted(loop.registry._skills)], created_at=f.NOW)
    advance_to(loop, policy, 'proposal.hypothesis.select')
    model = loop.registry.resolve('proposal.hypothesis.select').reviewer.model
    role = read_model_authorization(store.view())['roles']['scientific_reviewer']
    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self): return False
        @property
        def cache_write(self): return False
    client = LLMClient(role['base_url'], 'offline-fixture-key', role['identity']['model_id'],
        max_retries=0, billing_mode=role['billing_mode'], api_key_env='EDARA_OFFLINE_TEST_KEY',
        billing_prompt_token_upper_bound=role['request_input_token_bound'],
        billing_completion_token_upper_bound=role['request_output_token_bound'],
        network_policy=RawPolicy(**vars(load_network_policy({}))))
    model.transport = JournalModelTransport(ModelCallJournal(store), client=client, identity=role['identity'], ledger=None)
    model.parameters = dict(model.parameters, max_tokens=role['request_output_token_bound'])
    original_call = model.call
    previews, wires, bodies = [], [], []
    def preview_and_call(**kwargs):
        before = store.head(), model._ordinal
        preview = model.preview_call(**kwargs)
        assert (store.head(), model._ordinal) == before
        previews.append(deepcopy(preview))
        return original_call(**kwargs)
    monkeypatch.setattr(model, 'call', preview_and_call)
    class Response:
        def __init__(self, value): self.value = json.dumps(value).encode()
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return self.value
    def urlopen(request, timeout):
        wire = json.loads(request.data)
        wires.append(wire)
        assert wire['messages'] == previews[-1]['context']['messages']
        assert wire['max_tokens'] == previews[-1]['parameters']['max_tokens']
        body = response_body(previews[-1]['prompt']); bodies.append(body)
        task = body['response_task']; name, attempt = task['task_id'], task['attempt']
        inputs = body['inputs']
        fields = comparison_fields(inputs['anchor'], inputs['evidence_view'], inputs['candidates'])
        if name == 'full':
            assert len(wires) == 1
            text, finish, tokens, reasoning = '', 'length', role['request_output_token_bound'], role['request_output_token_bound']
        else:
            if name in {'h1', 'h2'}:
                row = deepcopy(fields['assessments'][int(name[1])-1])
                if name == 'h1': row['checks'][0].update(status='supported', verification=None)
                if name == 'h2' and (attempt == 0 or fail_second): row['checks'][0]['verification'] = ''
                answer = {'assessments': [row]}
            else:
                assert name == 'joint'
                answer = {k: v for k, v in fields.items() if k in COMPARISON_FIELDS and k != 'assessments'}
                replacement = deepcopy(body['comparison_assessments'][0]['assessment'])
                replacement['criteria'][0]['rationale'] = 'Source-grounded contribution remains bounded by the proposed target.'
                answer['assessment_replacements'] = [dict(candidate_id=replacement['candidate_id'], assessment=replacement,
                    rationale='Reconcile the original source with the common stage contribution criterion.')]
            text, finish, tokens, reasoning = json.dumps(answer), 'stop', 2, 0
        return Response(dict(model=role['identity']['model_id'], choices=[dict(finish_reason=finish,message={'content': text})],
            usage=dict(prompt_tokens=5, completion_tokens=tokens,total_tokens=5+tokens,completion_tokens_details={'reasoning_tokens': reasoning})))
    monkeypatch.setattr(client, '_open_live', lambda request, endpoint, *args: urlopen(request, client.timeout))
    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    try:
        loop.step(created_at=f.NOW, policy_model=policy)
        _, output_ref, plan = pending_plans(store.view())[0]
        assert plan['cause'] == 'output_truncated' and len(wires) == 1
        first = store.view().get('model_calls', plan['call_id'])
        failed_bytes = store.read_blob(ObjectRef.parse(first['response_ref']))
        loop.step(created_at=f.NOW, policy_model=policy)
        assert store.view().reference('context_resolutions', output_ref.sha256) is not None
        loop.step(created_at=f.NOW, policy_model=policy)
        if fail_second:
            assert [(b['response_task']['task_id'], b['response_task']['attempt']) for b in bodies] == [
                ('full', 0), ('h1', 0), ('h2', 0), ('h2', 1)]
            assert_failed_fixed_tasks(store, model)
            return
        assert [(b['response_task']['task_id'], b['response_task']['attempt']) for b in bodies] == [
            ('full',0),('h1',0),('h2',0),('h2',1),('joint',0)]
        assert all(wire['max_tokens'] == role['request_output_token_bound'] for wire in wires)
        completed = [row for row in read_skill_executions(store.view())
            if row['skill_invocation']['capability_id'] == 'proposal.hypothesis.select']
        assert len(completed) == 1 and completed[0]['skill_result']['status'] == 'completed'
        result = completed[0]['skill_result']
        comparison = store.view().get('research_artifacts', result['outputs']['comparison_sha256'])
        assert comparison['selected_candidate_id'] == bodies[-1]['inputs']['candidates']['candidates'][1]['candidate_id']
        saved = [store.view().get('research_artifacts', sha) for sha in result['output_artifact_sha256']]
        assessments = [row for row in saved if row['schema_version'] == ASSESSMENT]
        assert len(assessments) == 2
        assert assessments[0]['assessment']['checks'][0]['verification'] == ''
        normalizations = [store.view().read_object(ref) for _, ref in store.view().references('output_compositions')]
        assert any(row['call_id'] == assessments[0]['call_id'] and row['changes'] for row in normalizations)
        assert result['usage']['model_calls'] == 4  # Original length call remains in its context resolution.
        assert store.read_blob(ObjectRef.parse(first['response_ref'])) == failed_bytes
        calls = len(wires)
        for assessment in assessments:
            model.transport.obtain(assessment['call_id'])
        assert len(wires) == calls
        # Downstream tasks use the same regular ports and fake saved transport.
        model.transport = transports[1]
        monkeypatch.setattr(model, 'call', original_call)
        if author is None or review is None:
            author, review = downstream_responses(transports)
        monkeypatch.setattr(transports[0], 'response', author)
        monkeypatch.setattr(transports[1], 'response', review)
        advance_to(loop, policy, 'proposal.design.review')
        loop.step(created_at=f.NOW, policy_model=policy)
        from edara.agent.proposal_delivery import load_packet
        from evaluation.ai_idea_bench import build_submission
        packet = load_packet(store.view())
        assert packet['completion']['review_status'] == 'open_issues'
        assert packet['completion']['experiment_status'] == 'not_run'
        assert packet['materials']['candidate']['parent_candidate_id'] == comparison['selected_candidate_id']
        assert packet['materials']['issue_ledger']['issues'][0]['status'] == 'open'
        assert not any('execution-card' in ref.object_schema for _, ref in store.view().references('research_artifacts'))
        submission = build_submission(store.view())
        assert submission['candidate_count'] == 2 and submission['best_of_two'] is False
        assert submission['experiment_status'] == 'not_run'
        assert len(wires) == calls
    finally:
        LLMClient.clear_budget()


def downstream_responses(transports):
    from test_condition_aware_runtime import authored
    from test_proposal_delivery import plan_for
    from proposal_fixture import FakeProposer
    from edara.agent import proposal_delivery as delivery
    original_author, original_review = [transport.response for transport in transports]
    def author(prompt):
        body = json.loads(prompt)
        operation, inputs = body['operation'], body['inputs']
        if operation in {'design_method', 'design_research_plan'}:
            assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
        if operation == 'design_method':
            return authored(FakeProposer().design_method()[0])
        if operation == 'design_research_plan':
            plan = plan_for(inputs['candidate'], inputs['method'], inputs['evidence_view'])
            value = authored({key: value for key, value in plan.items() if key in delivery.PAYLOAD_FIELDS})
            for row in value['alignment']: row['paths'] = ['/research_question']
            return value
        return original_author(prompt)
    def review(prompt):
        body = json.loads(prompt)
        inputs = body['inputs']
        if body['operation'] == 'review_research_proposal':
            assert inputs['experiment']['experiment_status'] == 'not_run'
            assert inputs['comparison']['selected_candidate_id'] == inputs['candidate']['parent_candidate_id']
            return dict(issues=[dict(rule_id='hypothesis_evidence_gap', evidence_ids=[],
                message='Transfer remains a future verification obligation.')], coverage=dict(
                checked_ids=[row['item_id'] for row in body['coverage_manifest']], unresolved_ids=[]))
        return original_review(prompt)
    return author, review


def assert_failed_fixed_tasks(store, model):
    """Persisted failed batches remain inspectable after closing local models."""
    from types import SimpleNamespace
    from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef
    from edara.agent.proposal_condition_runtime import comparison_history, assessment_record, comparison_inputs
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_contracts import _digest
    from edara.agent import proposal_rubrics as rubrics
    with AgentStateStoreV2.open(store.run_dir, codecs=tuple(store._codecs.values()), validators=store._validators,
            writable=False, audit_on_open=False, allow_codec_superset=True) as reopened:
        view = reopened.view()
        assert view.get('run_control', 'current')['status'] == 'paused'
        assert view.get('run_control', 'current')['reason_code'] == 'model_output_invalid'
        feedback = [view.read_object(ref) for _, ref in view.references('output_feedback')][-1]
        saved = json.loads(feedback['errors']['completed_assessment_refs'])
        assert len(saved) == 1
        last_call = view.get('model_calls', feedback['call_ids'][-1])
        last_request = view.read_object(ObjectRef.parse(last_call['request_ref']))
        body = response_body(scientific_prompt(view, last_request))
        inputs = body['inputs']
        # A new read-only model view has no in-memory composition handles.
        fresh = SimpleNamespace(transport=SimpleNamespace(journal=SimpleNamespace(store=reopened)),
            _operation_prefix=model._operation_prefix, compositions=[])
        history = comparison_history(fresh, inputs['candidates'])
        assert history and all(row['call']['phase'] == 'committed' for row in history)
        assert [row['body']['response_task']['task_id'] for row in history] == ['full', 'h1', 'h2', 'h2']
        h1 = next(row for row in history if row['body']['response_task']['task_id'] == 'h1')
        original_inputs = comparison_inputs(inputs['anchor'], view.get('research_artifacts',
            inputs['evidence_view']['source_evidence_view_sha256']), inputs['candidates'], {})
        record = assessment_record(h1, inputs=original_inputs, rubric_config=rubrics.configuration())
        assert saved[0]['call_id'] == h1['call_id']
        assert saved[0]['artifact_ref']['sha256'] == _digest(record)
        assert reopened.read_object(ObjectRef.parse(saved[0]['artifact_ref'])) == record
        normalizations = [view.read_object(ref) for _, ref in view.references('output_compositions')]
        assert any(row['call_id'] == h1['call_id'] and row['changes'] for row in normalizations)
