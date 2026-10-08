"""Offline exact closure, followed by the existing user revision mechanism."""
import base64
from contextlib import contextmanager
from copy import deepcopy
import json
import shutil
from types import SimpleNamespace

import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from test_review_handoff import review_seed
from edara.agent import review_handoff, review_trial_closure as closure, research_revision
from edara.agent.contracts import canonical_json_bytes
from edara.agent.model_transport import DELIVERY_SCHEMA
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateStoreError, StateUpdate


def test_trial_close_cli_preview_is_read_only(tmp_path, monkeypatch):
    from edara.agent import cli
    data = dict(invocation_id='original', target='experiment', instructions='Repair actual gaps.')
    source = tmp_path / 'input.json'
    output = tmp_path / 'preview.json'
    source.write_text(json.dumps(data), encoding='utf-8')
    opened = []
    view = object()
    @contextmanager
    def open_store(path, **kwargs):
        opened.append(kwargs)
        yield SimpleNamespace(view=lambda: view)
    def preview(actual, invocation_id, **kwargs):
        assert actual is view and invocation_id == data['invocation_id']
        assert kwargs == dict(target=data['target'], instructions=data['instructions'], execution_id=None)
        return {'automatic_dispatch': False}
    monkeypatch.setattr(cli.runtime, 'open_store', open_store)
    monkeypatch.setattr(closure, 'preview', preview)
    monkeypatch.setattr(closure, 'apply', lambda *a, **kw: pytest.fail('Preview must not apply closure'))
    args = ['research', 'work-continuation', 'trial-close-preview', '--run-dir', str(tmp_path / 'run'),
            '--input', str(source), '--output', str(output)]
    assert cli.main(args) == 0
    assert opened == [dict(writable=False, audit_on_open=False)]
    assert json.loads(output.read_text()) == {'automatic_dispatch': False}
    args[2] = 'trial-close-apply'
    assert cli.parser().parse_args(args).continuation_command == 'trial-close-apply'


def test_closure_preserves_failure_and_requires_matching_revision(tmp_path, monkeypatch, request, review_seed):
    shutil.copytree(review_seed, tmp_path / 'run')
    setup = base.setup
    monkeypatch.setattr(base, 'setup', lambda *a, **kw: setup(*a, **kw, initialize=False))
    with AgentStateStoreV2.open(tmp_path / 'run',
            codecs=tuple({(c.kind, c.schema): c for c in (*base.CODECS, *base.native.CODECS)}.values()),
            validators=base.VALIDATORS, writable=True, audit_on_open=False) as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path / 'unused', monkeypatch, full=True)
        request.addfinalizer(loop.research_context.close)
        reviewer = transports[1]
        original = reviewer.obtain
        invocation = next(k for k, _ in store.view().references('skill_invocations')
                          if store.view().reference('executions', k) is None)
        grant = review_handoff.preview(store.view(), invocation)
        review_handoff.apply(store, grant, reason='Offline one-send Review', created_at=base.NOW)
        sends = []
        def delivery(call_id):
            sends.append(call_id)
            reviewer.journal.dispatch(call_id)
            raw = canonical_json_bytes(dict(model=reviewer.identity['model_id'],
                choices=[dict(finish_reason=None, message=dict(content='', reasoning_content='fixture reasoning'))],
                usage=dict(prompt_tokens=5, completion_tokens=7, total_tokens=12)))
            reviewer.journal.save_response(call_id, canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,
                provider_response_base64=base64.b64encode(raw).decode(), budget_attempt=None)),
                usage=dict(input_tokens=5, output_tokens=7, total_tokens=12))
            return original(call_id)
        monkeypatch.setattr(reviewer, 'obtain', delivery)
        loop.resume(created_at=base.NOW, verify=False)
        loop.step(created_at=base.NOW, policy_model=policy)
        assert len(sends) == 1 and not subject.calls
        assert loop.status()['status'] == 'paused'
        monkeypatch.setattr(reviewer, 'obtain', lambda *_: pytest.fail('Closure must not ask the Reviewer again'))
        from edara.agent.proposal_review_v3 import saved_full_inputs
        frozen = saved_full_inputs(store.view(), invocation)
        target = frozen['execution_preflight']['experiment_sha256']
        instructions = 'Repair the actual frozen execution preflight and analysis conflicts; no Reviewer verdict exists.'
        before_head = store.head()
        collections = ('model_calls', 'review_handoffs', 'review_input_snapshots', 'skill_invocations',
                       'executions', 'turn_outcomes', 'research_artifacts', 'action_attempts',
                       'subject_calls', 'network_operations', 'connection_recovery')
        before = {name: dict(store.view().references(name)) for name in collections}
        ledger_path = review_seed.parent / 'campaign' / 'research.json'
        ledger_before = ledger_path.read_bytes()
        plan = closure.preview(store.view(), invocation, target=target, instructions=instructions)
        assert store.head() == before_head and not store.view().references(closure.COLLECTION)
        assert plan['diagnostic']['error_type'] == 'final_missing' and plan['scientific_verdict'] is None
        trial = review_handoff.trial_call(store.view(), review_handoff.current(store.view(), invocation))
        for changes in ({'phase': 'dispatched'}, {'phase': 'prepared'}, {'phase': 'committed'},
                        {'usage': None}, {'response_ref': None}):
            with monkeypatch.context() as uncertain:
                uncertain.setattr(review_handoff, 'trial_call', lambda *_, changes=changes: dict(trial, **changes))
                with pytest.raises(StateStoreError, match='in-flight, unknown or consumed'):
                    closure.preview(store.view(), invocation, target=target, instructions=instructions)
        from edara.agent import model_transport
        saved_reader = model_transport.read_provider_delivery
        for content, finish, reasoning in [('{}', 'stop', 'reason'), ('', 'length', 'reason'), ('', 'stop', '')]:
            def different(*a, **kw):
                response, attempt = saved_reader(*a, **kw)
                response['choices'][0] = dict(finish_reason=finish,
                    message=dict(content=content, reasoning_content=reasoning))
                return response, attempt
            with monkeypatch.context() as fault:
                fault.setattr(model_transport, 'read_provider_delivery', different)
                with pytest.raises(StateStoreError, match='Only received final_missing'):
                    closure.preview(store.view(), invocation, target=target, instructions=instructions)
        bad = deepcopy(plan)
        bad['response_ref']['sha256'] = '0' * 64
        with pytest.raises(StateStoreError, match='preview changed'):
            closure.apply(store, bad, reason='Wrong response', created_at=base.NOW)
        receipt = closure.apply(store, plan, reason='Received delivery has no scientific answer', created_at=base.NOW)
        assert receipt['requires_matching_revision'] and not receipt['automatic_dispatch']
        assert ledger_path.read_bytes() == ledger_before
        for name, refs in before.items():
            assert dict(store.view().references(name)) == refs
        assert store.view().get('model_calls', sends[0])['phase'] == 'received'
        from edara.agent.turn_state import pending_turn
        from edara.agent.model_recovery import active_calls
        assert pending_turn(store.view()) is None
        assert sends[0] not in dict(active_calls(store.view()))
        # Historical views before the marker retain their pending turn and call.
        historical = store.view(before_head)
        assert pending_turn(historical)['turn_id'] == plan['turn_id']
        assert sends[0] in dict(active_calls(historical))
        with pytest.raises(StateStoreError, match='unclosed paused'):
            closure.apply(store, plan, reason='Duplicate', created_at=base.NOW)
        with pytest.raises(StateStoreError, match='requires_matching_revision'):
            loop.resume(created_at=base.NOW, verify=False)
        assert loop.status()['status'] == 'paused'
        with pytest.raises(StateStoreError, match='substitute its required revision'):
            research_revision.apply(store, expected=store.head(), target=target,
                instructions='A different request', created_at=base.NOW)
        # Check the closure validator itself, so an unrelated validator cannot
        # accidentally provide the protection against a direct old commit.
        prepared_ref = ObjectRef.parse(plan['prepared_ref'])
        prepared = store.read_object(prepared_ref)
        from edara.agent.skill_contracts import build_skill_result
        from edara.agent.execution_state import prepare_skill_execution_batch
        result = build_skill_result(skill_spec=prepared['skill_spec'], invocation=prepared['invocation'],
            status='failed', outcome='not_assessed', failure_class='plan_error', reason_code='model_output_invalid',
            outputs={}, output_artifact_sha256=[],
            usage=dict(cost_microusd=0, model_calls=0, network_requests=0, executor_calls=1), created_at=base.NOW)
        attempted = prepare_skill_execution_batch(store, prepared_ref=prepared_ref, result=result)
        with pytest.raises(StateStoreError, match='Closed Review cannot execute'):
            closure.validate_transition(store.view(staged_refs=tuple(u.value for u in attempted.updates)), attempted)
        with pytest.raises(StateStoreError, match='Closed Review cannot execute'):
            closure.validate_transition(store.view(), CommitBatch((StateUpdate('skill_invocations',
                'another-invocation', prepared_ref),), reason='invalid'))
        with pytest.raises(StateStoreError, match='Closed Review cannot execute'):
            closure.validate_transition(store.view(), CommitBatch((StateUpdate('turn_decisions',
                'another-turn', ObjectRef.parse(plan['turn_ref'])),), reason='invalid'))
        with pytest.raises(StateStoreError, match='Closed Review cannot execute'):
            closure.validate_transition(store.view(), CommitBatch((StateUpdate('model_calls',
                sends[0], ObjectRef.parse(plan['call_ref'])),), reason='invalid'))
        revised = research_revision.apply(store, expected=store.head(), target=target,
            instructions=instructions, execution_id=plan['producer_invocation_id'], created_at=base.NOW)
        assert closure.matching_revision(store.view(), closure.closed(store.view(), invocation)) == revised['request']
        assert closure.resume_blocker(store.view()) is None
        from edara.agent.research_kernel import native_kernel
        from edara.agent.plan_state import read_plan
        turn = native_kernel(store.view()).prepare_turn(plan=read_plan(store.view()))
        assert turn.auto_action is None
        assert any(a['action_type'] == 'propose_plan_delta' for a in turn.legal_actions)
        assert not any(a['action_type'] == 'execute_skill' and a['plan_node_id'] == plan['plan_node_id']
                       for a in turn.legal_actions)
        loop.resume(created_at=base.NOW, verify=False)
        assert loop.status()['status'] == 'running' and len(sends) == 1 and not subject.calls
        assert ledger_path.read_bytes() == ledger_before
        # The seed's prerequisite-only isolation is identical during replay;
        # all trial, closure, turn, accounting and revision validators run.
        from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
        old_rejection = ProposalDesignCoordinator.scientific_rejection_exhausted
        with monkeypatch.context() as replay:
            replay.setattr(ProposalDesignCoordinator, 'scientific_rejection_exhausted',
                lambda self, context, node, **kw: False if context.store.view.state_ref.sequence <= grant['source_state_ref']['sequence']
                else old_rejection(self, context, node, **kw))
            assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('material,action,sequence,allowed', [
    ('revision:revision-bound', 'propose_plan_delta', 12, True),
    ('supplement:revision-bound', 'propose_plan_delta', 12, True),
    ('revision:revision-other', 'propose_plan_delta', 12, False),
    ('revision:revision-bound', 'execute_skill', 12, False),
    ('revision:revision-bound', 'propose_plan_delta', 9, False),
    ('unused', 'pause', 12, True),
    ('unused', 'pause', 9, False),
])
def test_pending_revision_planning_turn_retains_exact_binding(monkeypatch, material, action, sequence, allowed):
    from edara.agent import native_routing, research_kernel, plan_state, turn_state, parameterized_planning
    row = {'plan_node_id': 'closed-review'}
    revision = dict(request_id='revision-bound', source_state_ref={'sequence': 10})
    view = SimpleNamespace(get=lambda *_: None, references=lambda *_: ())
    monkeypatch.setattr(closure, 'records', lambda _: [row])
    monkeypatch.setattr(closure, 'matching_revision', lambda *_: revision)
    monkeypatch.setattr(research_kernel, 'native_kernel', lambda _: SimpleNamespace(_prioritized_revision_enabled=lambda: True))
    monkeypatch.setattr(native_routing, 'native_routing_context', lambda _: None)
    monkeypatch.setattr(plan_state, 'read_plan', lambda _: None)
    monkeypatch.setattr(research_revision, 'prioritized_request', lambda *_: None)
    monkeypatch.setattr(turn_state, 'pending_turn', lambda _: dict(selected_action={'action_type': action}, source_state_ref={'sequence': sequence}))
    monkeypatch.setattr(parameterized_planning, 'turn_materials', lambda *_: [material])
    assert (closure.resume_blocker(view) is None) is allowed


@pytest.mark.parametrize('node_state,expected', [
    ('invalidated', closure.REVIEW_HANDOFF_REQUIRED),
    ('superseded', closure.REVIEW_HANDOFF_REQUIRED),
    ('ready', 'closed_review_revision_impact_missing'),
])
def test_revision_completion_stops_before_next_policy_or_review(monkeypatch, node_state, expected):
    from edara.agent.native_loop import NativeResearchLoop
    row = dict(plan_node_id='closed-review', invocation_id='closed-invocation', prepared_ref={'old': True})
    revision = dict(request_id='revision-bound')
    def get(collection, key):
        if collection == 'revision_outcomes': return {'retained': 'scientific outcome'}
        if collection == 'plan_nodes': return {'node': {'state': node_state}}
        return None
    objects = {}
    view = SimpleNamespace(get=get, references=lambda *_: (), read_object=lambda ref: objects[ref])
    monkeypatch.setattr(closure, 'records', lambda _: [row])
    monkeypatch.setattr(closure, 'matching_revision', lambda *_: revision)
    pauses = []
    def pause(**kwargs):
        pauses.append(kwargs)
        return {'status': 'paused'}
    loop = SimpleNamespace(status=lambda: {'status': 'running'}, store=SimpleNamespace(view=lambda: view),
        pause=pause, select_next=lambda **kw: pytest.fail('No next Policy call is authorized'),
        execute_pending=lambda **kw: pytest.fail('No next Reviewer call is authorized'))
    assert NativeResearchLoop._step(loop, created_at=base.NOW, policy_model=object()) == {'status': 'paused'}
    assert pauses[0]['diagnostic']['error_type'] == expected
    assert get('revision_outcomes', 'revision-bound') == {'retained': 'scientific outcome'}
    for collection, value in (
            ('skill_invocations', dict(invocation=dict(plan_node_id='new-review', capability_id='proposal.design.review'))),
            ('turn_decisions', dict(selected_action=dict(action_type='execute_skill', plan_node_id='new-review', capability_id='proposal.design.review'))),
            ('run_control', dict(status='running'))):
        ref = object()
        objects[ref] = value
        batch = SimpleNamespace(updates=[SimpleNamespace(collection=collection, key='new', value=ref)])
        with pytest.raises(StateStoreError, match=closure.REVIEW_HANDOFF_REQUIRED if collection != 'run_control' else expected):
            closure.validate_transition(view, batch)
