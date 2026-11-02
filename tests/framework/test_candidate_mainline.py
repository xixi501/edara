"""Candidate-first entry and frozen contract/transition boundaries; offline only."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds, research_scope, search_obligations, technical_recovery
from edara.framework.policy.offers import offers_from_view, offer_to_decision
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config, CAP
from tests.framework.test_topic_core_gate import harness

POLICY = search_obligations.CANDIDATE_PROTOCOL


@pytest.mark.parametrize('used,turns', [(0, 0), (1, 1), (7, 1), (8, 1), (1, 2)])
def test_candidate_query_limits_keep_caps_without_core_review_or_four_query_floor(used, turns):
    original = research_scope.focused()
    scope = research_scope.for_policy(original, POLICY)
    bounds = research_scope.query_contract(scope,
        dict(queries=used, rounds=turns, evaluations=0, latest_verdict=None), {'queries': used})
    assert original['per_core']['min_queries'] == 4
    assert bounds['min_queries'] == 1 and bounds['max_queries'] == 8-used
    assert bool(bounds['blocking_reason']) == (used == 8 or turns == 2)


@pytest.mark.parametrize('bad_scope', [None, '', '   '])
def test_two_new_batch_needs_report_every_missing_scope_together(research, bad_scope):
    from tests.framework.test_policy_offers import view
    from edara.framework.policy.atom_evidence import atom_binding, limits
    db, _, _ = research
    observation = view(research)
    observation.update(task_constraint_protocol='mainline-task/v3', research_scope=research_scope.focused(),
        atom_evidence_targets=[atom_binding(db.conn, key) for key in ('e1', 'e2')],
        atom_evidence_limits=limits(), atom_evidence_needs=[],
        core_evidence_budget={'stage': {'queries': 0}, 'usage': {key: dict(queries=0, rounds=0,
            evaluations=0, latest_verdict=None) for key in ('e1', 'e2')}})
    offer = next(o for o in offers_from_view(observation) if o.operation == 'atom_evidence_batch')
    members = []
    for key in ('e1', 'e2'):
        alias = next(k for k, v in offer.catalog.items() if v['id'] == key)
        member = {'target_ref': alias, 'problem_refs': [], 'queries': ['bounded query']*4,
            'max_results': 2, 'requested_need': 'support', 'approach': 'Read the original source',
            'expected_information': 'The actual source relation'}
        if bad_scope is not None:
            member['search_scope'] = bad_scope
        members.append(member)
    task = {'members': members}
    assert not Draft202012Validator(offer.task_schema).is_valid(task)
    with pytest.raises(FrameworkError) as caught:
        offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Check both sources', 'research_task': task})
    diagnostics = caught.value.diagnostics
    assert 'members.0' in json.dumps(diagnostics) and 'members.1' in json.dumps(diagnostics)
    for member in members:
        member['search_scope'] = 'The source proposition under its measured conditions'
    assert Draft202012Validator(offer.task_schema).is_valid(task)
    decision = offer_to_decision(offer, {'offer_id': offer.offer_id, 'reason': 'Check both sources', 'research_task': task})
    assert len(decision.parameters['members']) == 2


def test_same_round_transition_is_readonly_until_apply_and_keeps_successor_paused(research):
    db, service, contract = research
    receipt = start_round(db, research_rounds.preview(db.conn, make_round_request(db, service, contract)))
    runtime = RuntimeService(db.conn)
    parent = runtime.submit({'kind': 'policy', 'policy_run_id': 'old-policy'}, idempotency_key='old-policy',
        source='cli', budget_microusd=CAP, config=policy_config(receipt))
    runtime.control(parent['execution_id'], 'pause', expected_control_revision=parent['control_revision'],
                    idempotency_key='pause-old', reason='Explicit offline transition fixture')
    frozen = deepcopy(runtime.get_execution(parent['execution_id']))
    before = db.conn.total_changes
    proposed = technical_recovery.preview(db.conn, parent['execution_id'], policy=POLICY)
    assert proposed['applicable'], proposed
    assert db.conn.total_changes == before
    budget = runtime.budget()
    options = dict(expected_preview_id=proposed['preview_id'], expected_control_revision=frozen['control_revision'],
                   idempotency_key='adopt-candidate', reason='User selected grounded drafts before exploration', policy=POLICY)
    with pytest.raises(FrameworkError, match='fresh preview'):
        technical_recovery.apply(db.conn, parent['execution_id'], **{**options, 'expected_preview_id': 'stale'})
    assert RuntimeService(db.conn).budget() == budget and research_rounds.effective_policy(db.conn) != POLICY
    result = technical_recovery.apply(db.conn, parent['execution_id'], **options)
    assert technical_recovery.apply(db.conn, parent['execution_id'], **options) == result
    successor = runtime.get_execution(result['successor_execution_id'])
    assert successor['status'] == 'paused' and successor['inflight'] == 0
    assert successor['config']['round_id'] == receipt['round_id']
    assert runtime.get_execution(parent['execution_id']) == frozen
    assert runtime.budget() == budget
    assert search_obligations.current_policy(db.conn) == POLICY
    assert research_rounds.get(db.conn, receipt['round_id'])['evidence_search_policy'] == research_rounds.POLICY
    with pytest.raises(FrameworkError, match='predates'):
        research_rounds.require_active_execution(db.conn, frozen)


def test_existing_http_recovery_entry_exposes_transition_without_starting_worker(research, monkeypatch):
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app
    db, service, contract = research
    receipt = start_round(db, research_rounds.preview(db.conn, make_round_request(db, service, contract)))
    runtime = RuntimeService(db.conn)
    parent = runtime.submit({'kind': 'policy', 'policy_run_id': 'http-old'}, idempotency_key='http-old',
        source='cli', budget_microusd=CAP, config=policy_config(receipt))
    runtime.control(parent['execution_id'], 'pause', expected_control_revision=parent['control_revision'],
                    idempotency_key='http-pause', reason='Explicit policy conversion fixture')
    original = runtime.get_execution(parent['execution_id'])
    app = create_app([db.path.parent])
    monkeypatch.setattr(app.state.policy_workers, '_start_thread', lambda *a, **k: pytest.fail('Unexpected worker'))
    with TestClient(app) as client:
        run = client.get('/api/runs').json()['runs'][0]['run_id']
        endpoint = f"/api/runs/{run}/executions/{parent['execution_id']}/technical-recovery"
        before = db.path.read_bytes()
        response = client.get(endpoint + '-preview', params={'policy': POLICY})
        assert response.status_code == 200, response.text
        assert db.path.read_bytes() == before
        proposed = response.json()
        applied = client.post(endpoint, json={'policy': POLICY, 'idempotency_key': 'http-adopt',
            'expected_preview_id': proposed['preview_id'], 'expected_control_revision': proposed['control_revision'],
            'reason': 'Approved offline transition; keep paused'})
        assert applied.status_code == 200, applied.text
        successor = runtime.get_execution(applied.json()['successor_execution_id'])
        assert successor['status'] == 'paused' and successor['inflight'] == 0
        assert runtime.get_execution(parent['execution_id']) == original


@pytest.mark.parametrize('transition,source_cap,source_binding', [(False, False, False), (True, False, False),
                         (False, True, False), (False, False, True)],
                         ids=['new-policy', 'same-round-successor', 'source-cap-revision', 'source-binding-revision'])
def test_grounded_drafts_then_actual_dependency_search_and_independent_plan_gate(tmp_path, monkeypatch, transition, source_cap, source_binding):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.p1a.db import Database
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.offers import OfferSelection
    from tests.framework.test_topic_core_workflow import (prepare_case, fixed_http, config_for,
        MixedAuthor, MixedEvidence, Search, ATOMS)
    from tests.framework.test_policy_offer_integration import reviewers
    from tests.framework.test_policy_experiments import PlanAuthor
    from tests.framework.test_policy_research_loop import TracingDispatcher
    from tests.framework.test_research_plan_workflow import PlanWorkflowPolicy, verify_topic
    from edara.framework.research.fake import FakeStageClient

    # The same packet-reference contract must survive every stage consumer.
    original_opinion = FakeStageClient.response
    typed_review_stages = set()
    qualified_progress_stages = set()
    partial_versions = []
    source_revision = source_cap or source_binding
    def cite_actual_question(self, request):
        value = original_opinion(self, request)
        # v2 merges alignment into the always-on constraints/RQ guards.
        guard = 'alignment' if 'alignment' in value.get('items', {}) else 'constraints'
        if request.get('role') == 'reviewer' and guard in value.get('items', {}):
            value['items'][guard]['evidence_ids'].append('packet:/topic/questions/0')
            typed_review_stages.add(request['stage'])
            if source_revision and request['stage'] == 'idea' and not partial_versions:
                partial_versions.append(request['packet']['target']['version_id'])
                value['items']['rq:rq-1'] = {'verdict': 'partial', 'reason': 'The proposed contrast needs an explicit boundary.',
                    'evidence_ids': [], 'required_changes': ['Specify the comparison boundary before promotion.']}
        return value
    monkeypatch.setattr(FakeStageClient, 'response', cite_actual_question)

    class CandidateThenPlan(PlanWorkflowPolicy):
        def select(self, offers, observation, **kwargs):
            assert len(self.selections) < 40, 'No progress: ' + repr(self.selections[-3:])
            enabled = [o for o in offers if o['enabled']]
            from edara.framework.policy.reopening import advancing, RESEARCH_PROTOCOL
            assert observation['qualified_reopen_protocol'] == RESEARCH_PROTOCOL
            qualified = {v['version_id']: v['kind'] for v in observation['research']['artifacts']
                         if v['eligibility']['qualification'] == 'eligible'}
            qualified_progress_stages.update(qualified.values())
            assert not any(o['action'] == 'author_artifact' and o['target_version'] in qualified
                           and o['operation'] in {'revise', 'fork'} for o in enabled)
            if advancing(observation):
                assert not any(o['artifact_kind'] == 'idea' and o['operation'] == 'create' for o in enabled)
            assert not any(o['operation'] in {'paper_selection', 'core_draft', 'core_review', 'core_exploration'} for o in enabled)
            search = observation['search_obligations']
            active = [c for c in observation['candidates'] if c['version_id'] in observation['research_tree']['active_version_ids']]
            revisions = [o for o in enabled if o['action'] == 'author_artifact' and o['operation'] == 'revise'
                         and o['target_version'] in {c['version_id'] for c in active}]
            if not search['topic_search']['completed']:
                offer = next(o for o in enabled if o['action'] == 'seek_evidence' and o['operation'] != 'atom_evidence')
                task = {'problem_refs': [k for k, v in offer['catalog'].items() if v['kind'] == 'problem'],
                    'queries': ['initial topic query'], 'max_results': 2, 'approach': 'Explore the original Topic',
                    'expected_information': 'A recorded targeted source search'}
            elif source_revision and revisions and (revisions[0]['parameters'].get('source_recovery') or
                    any(c['eligibility']['review_completed'] and c['eligibility']['qualification'] != 'eligible' for c in active)):
                offer = revisions[0]
                recovery = offer['parameters'].get('source_recovery')
                evidence = {ATOMS[0]}
                if not recovery:
                    basis = search['author_basis']['evidence']
                    if source_binding and ATOMS[2] not in {v['id'] for v in offer['catalog'].values()}:
                        # Use the actual paged inspection path: default windows
                        # may omit this older carried statement after searches.
                        offer = next(o for o in enabled if o['operation'] == 'material_page'
                            and o['parameters'].get('collection') == 'evidence'
                            and o['parameters']['cursor'] == observation['pagination']['evidence']['next_cursor'])
                        selected = OfferSelection(offer_id=offer['offer_id'], reason='Inspect the retained source before citing it',
                            research_task={'purpose': 'Read the next evidence page for the source boundary.'})
                        self.selections.append(selected.model_dump(mode='json'))
                        return selected
                    evidence.add(ATOMS[2] if source_binding else next(v['id'] for v in offer['catalog'].values()
                        if v['kind'] == 'evidence' and not basis[v['id']]['search_completed']))
                task = {'problem_refs': [k for k,v in offer['catalog'].items() if v['kind'] == 'problem'],
                        'evidence_refs': [k for k,v in offer['catalog'].items() if v['kind'] == 'evidence' and v['id'] in evidence],
                        'change': 'paired comparison with explicit source boundary' if recovery else 'paired comparison with an additional boundary source',
                        'approach': 'Keep the required question and limitations explicit.',
                        'expected_information': 'A revised draft for a fresh independent Review.'}
            elif observation['research_tree']['active_version_ids'] and search['atoms']['pending']:
                pending = {a['atom_id'] for a in search['atoms']['targets'] if a['blocking_reasons']}
                offer = next(o for o in enabled if o['operation'] == 'atom_evidence_batch')
                target = next(t for t in offer['parameters']['targets'] if t['atom_id'] in pending)
                task = {'problem_refs': [], 'queries': ['mechanism query'] * (4 if source_cap else 1), 'max_results': 2,
                    'requested_need': 'support', 'search_scope': 'The reported mechanism and its actual boundary',
                    'approach': 'Search and read the candidate dependency', 'expected_information': 'Evidence and counterevidence'}
                alias = next(k for k, v in offer['catalog'].items() if v['id'] == target['atom_id'])
                task = {'members': [{**task, 'target_ref': alias}]}
            else:
                selected = super().select(offers, observation, **kwargs)
                offer = next(o for o in offers if o['offer_id'] == selected.offer_id)
                if offer['action'] in {'author_artifact', 'assess_evidence'}:
                    task = dict(selected.research_task)
                    task['evidence_refs'] = [a for a in task.get('evidence_refs', []) if offer['catalog'][a]['id'] == ATOMS[0]]
                    selected = selected.model_copy(update={'research_task': task})
                    self.selections[-1] = selected.model_dump(mode='json')
                if offer['action'] == 'conclude':
                    aliases = {v['id']: k for k, v in offer['catalog'].items() if v['kind'] == 'search'}
                    task = {**selected.research_task, 'search_dispositions': [
                        {'search_refs': [aliases[s['job_id']]], 'outcome': 'deferred', 'source_refs': [],
                         'reason': 'Keep the initial search; the exact candidate dependency was read and reviewed.'}
                        for s in observation['run_requirements']['searches']]}
                    selected = selected.model_copy(update={'research_task': task})
                    self.selections[-1] = selected.model_dump(mode='json')
                return selected
            selected = OfferSelection(offer_id=offer['offer_id'], reason='Advance only actual candidate dependencies', research_task=task)
            self.selections.append(selected.model_dump(mode='json'))
            return selected

    trace = []
    from tests.framework.test_p1a_max_capacity import maximum_profile
    profile = fixed_http(monkeypatch, trace, profile_override=maximum_profile() if transition else None)
    if transition:
        from edara.framework.providers import live as provider
        from tests.framework.test_capacity_recovery import rejection
        original_send = provider.send_raw
        rejected = []
        wrapped = []
        async def capacity_fault(prepared, configured):
            if not rejected:
                rejected.append(prepared.body['messages'])
                trace.append({'event': 'capacity_rejection'})
                return rejection(prepared)
            packet = json.loads(prepared.body['messages'][-1]['content'])
            raw = await original_send(prepared, configured)
            if 'section_text' in packet and not wrapped:
                import base64
                body = json.loads(base64.b64decode(raw.body_base64))
                message = body['choices'][0]['message']
                value = json.loads(message['content'])
                message['content'] = '```json\n' + json.dumps({**value,'section_title':packet['section_title']})
                wrapped.append(message['content'])
                raw = raw.model_copy(update={'body_base64':base64.b64encode(json.dumps(body).encode()).decode()})
            return raw
        monkeypatch.setattr(provider, 'send_raw', capacity_fault)
    # Batch workers open their own connections; replace only their provider
    # clients, retaining the real batch/consumer/independent Critic pipeline.
    monkeypatch.setattr('edara.framework.policy.runtime._p2_clients', lambda worker_db, config, budget:
        {role: LiveModelClient(worker_db, profile, budget_microusd=budget, phase='p2') for role in ('cross', 'critic')})
    if source_cap:
        # This cache-carryover fixture has no fresh-processing round scope.
        # Exercise its default candidate allowance with a small validated cap;
        # actual reservations and all stage/atom accounting remain unmodified.
        focused = research_scope.focused
        def bounded_default(value=None):
            scope = focused(value)
            if value is None:
                scope['max_core_evidence_queries'] = scope['per_core']['max_queries'] = 4
            return focused(scope)
        monkeypatch.setattr(research_scope, 'focused', bounded_default)
    def unbound_source(db):
        # A valid carried statement needs its own independently verified
        # technical relation; being admitted does not fabricate that relation.
        db.execute("UPDATE evidence SET kind='statement' WHERE evidence_id=?", (ATOMS[2],))
        db.conn.commit()
    workspace, receipt, old = prepare_case(tmp_path/'candidate', policy=search_obligations.CORE_PROTOCOL if transition else POLICY,
        source_setup=unbound_source if source_binding else None)
    db = Database(workspace/'research.db')
    try:
        config = {**config_for(receipt, profile), 'evidence_search_policy': POLICY}
        live = LiveModelClient(db, profile, budget_microusd=CAP, phase='p2')
        class RevisingAuthor(MixedAuthor):
            def response(self, packet):
                value = super().response(packet)
                if source_revision and packet['task']['proposed_change'].startswith('paired comparison with') and 'falsifier' in value:
                    value['falsifier'] += ' ' + packet['task']['proposed_change']
                if source_revision and packet.get('source_recovery'):
                    # The author must change its actual scientific payload;
                    # narrowing the selected inputs alone cannot erase an old
                    # citation or a motivation/upstream dependency.
                    value['evidence_ids'] = [ATOMS[0]]
                return value
        author = RevisingAuthor(db, live)
        selector = CandidateThenPlan(trace=trace, case_id='candidate')
        obsolete_audits = []
        class InterruptedHandoff(TracingDispatcher):
            def dispatch(self, decision):
                result = super().dispatch(decision)
                if not transition and not source_revision and not obsolete_audits and decision.artifact_kind == 'method':
                    from tests.framework.test_stale_step_lifecycle import stale_audit, saved
                    from edara.framework.execution.context import current_context
                    execution = RuntimeService(db.conn).get_execution(current_context(db.conn)['execution_id'])
                    root, child, operation = stale_audit(db, execution, run=loop.run_id, historical=True)
                    from edara.framework.policy.entrypoints import start_job, finish_job
                    from edara.framework.policy.failure_recovery import capture
                    failed = start_job(db, kind='fixture_bounded_replan', phase='policy_actions', payload={'retained': 'task-local'})
                    failure = capture(db.conn, {'action': 'seek_evidence'}, {'topic_core': {'round_id': receipt['round_id']}},
                        FrameworkError('atom_evidence_stopped', 'Original bounded source work remains recorded'), job_id=failed)
                    finish_job(db, failed, status='blocked', result={'failure': failure}, error='Original bounded task failure')
                    obsolete_audits.append({'root': root, 'child': child, 'operation': operation,
                        'raw': saved(db, 'execution_raw_responses')[-1], 'replannable_job': dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (failed,)))})
                return result
        dispatcher = InterruptedHandoff(workspace, mode='fake', scout_search=Search(),
            evidence_assessor=MixedEvidence(db, live), reviewers=reviewers(db),
            p2_clients={'idea': author, 'method': author, 'cross': live, 'critic': live}, p3_editor=author,
            experiment_clients={'experiment_plan': PlanAuthor(db)}, admission_mode='fake',
            admission_model_config=profile.model_dump(mode='json'))
        startup = {}
        if transition:
            from edara.framework.execution.context import execution_scope
            from edara.framework.policy.entrypoints import start_job, finish_job
            from edara.framework.policy.runtime import freeze_runtime_config
            runtime = RuntimeService(db.conn)
            old_config = freeze_runtime_config({**config_for(receipt, profile), 'author_review_routing': 'author-review/v1'})
            parent = runtime.submit({'kind': 'policy', 'policy_run_id': 'paused-predecessor'},
                source='cli', idempotency_key='predecessor', config=old_config, budget_microusd=CAP)
            with execution_scope(db, kind='policy', execution_id=parent['execution_id']):
                parked = start_job(db, kind='unfinished-local-consumer', phase='p1a', payload={'retained': True})
                finish_job(db, parked, status='blocked', error='Historical interrupted consumer')
                runtime.finish(parent['execution_id'], 'paused', error='Historical control boundary')
            state = runtime.get_execution(parent['execution_id'])
            runtime.control(parent['execution_id'], 'pause', expected_control_revision=state['control_revision'],
                            idempotency_key='pause-before-transition')
            frozen_parent = dict(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?', (parent['execution_id'],)))
            proposed = technical_recovery.preview(db.conn, parent['execution_id'], policy=POLICY)
            adopted = technical_recovery.apply(db.conn, parent['execution_id'], policy=POLICY,
                expected_preview_id=proposed['preview_id'], expected_control_revision=proposed['control_revision'],
                idempotency_key='fixture-transition', reason='Offline continuation to the original Plan boundary')
            successor = runtime.get_execution(adopted['successor_execution_id'])
            runtime.control(successor['execution_id'], 'resume', expected_control_revision=successor['control_revision'],
                            idempotency_key='fixture-start-successor')
            config = successor['config']
            startup = {'run_id': successor['command']['policy_run_id'], 'execution_id': successor['execution_id'], 'resume': True}
        loop = PolicyLoop(workspace, selector, dispatcher, mode='fake', execute=True, budget_microusd=CAP,
            audit_model=selector, config=config, **startup)
        # Stop after a paid source screen has been saved. Its own query changes
        # an unreviewed candidate's derived eligibility before the next resume.
        from edara.framework.policy import atom_evidence
        from edara.framework.execution.context import current_context
        from edara.framework.execution.service import RuntimeControlError
        source_call = atom_evidence._call
        screened = []
        screen_calls = []
        def pause_after_screen(worker_db, client, parent_job, kind, system, packet, transform):
            value = source_call(worker_db, client, parent_job, kind, system, packet, transform)
            if kind == 'atom_evidence_screen' and not screened:
                child = dict(worker_db.fetchone("SELECT * FROM jobs WHERE kind=? AND status='done' ORDER BY rowid DESC LIMIT 1", (kind,)))
                screened.append(child)
                screen_calls.extend(dict(r) for r in worker_db.fetchall('SELECT * FROM calls WHERE job_id=? ORDER BY rowid', (child['job_id'],)))
                runtime = RuntimeService(worker_db.conn)
                state = runtime.get_execution(current_context(worker_db.conn)['execution_id'])
                runtime.control(state['execution_id'], 'pause', expected_control_revision=state['control_revision'],
                                idempotency_key='pause-paid-source-screen')
                raise RuntimeControlError('execution_paused', 'Offline interruption after original paid screen')
            return value
        monkeypatch.setattr(atom_evidence, '_call', pause_after_screen)
        if transition:
            # Interrupt a real round-stamped program route after it is frozen,
            # before dispatch. A completed-run replay never exercises this path.
            from edara.framework.policy import author_review
            choose_review = author_review.choose
            interrupted = []
            def pause_after_route(running, step, observation):
                selected = choose_review(running, step, observation)
                if selected is not None and not interrupted:
                    interrupted.append(step['step_id'])
                    state = running.runtime.get_execution(running.execution_id)
                    running.runtime.control(running.execution_id, 'pause',
                        expected_control_revision=state['control_revision'], idempotency_key='pause-frozen-review-route')
                return selected
            monkeypatch.setattr(author_review, 'choose', pause_after_route)
        result = loop.run()
        assert result['status'] == 'paused' and screened, result
        runtime = RuntimeService(db.conn)
        state = runtime.get_execution(loop.execution_id)
        runtime.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
                        idempotency_key='resume-paid-source-screen')
        loop = PolicyLoop(workspace, selector, dispatcher, mode='fake', execute=True, budget_microusd=CAP,
            audit_model=selector, config=config, run_id=loop.run_id, execution_id=loop.execution_id, resume=True)
        result = loop.run()
        if transition:
            assert result['status'] == 'paused' and interrupted, result
            runtime = RuntimeService(db.conn)
            state = runtime.get_execution(loop.execution_id)
            runtime.control(loop.execution_id, 'resume', expected_control_revision=state['control_revision'],
                                 idempotency_key='resume-frozen-review-route')
            loop = PolicyLoop(workspace, selector, dispatcher, mode='fake', execute=True, budget_microusd=CAP,
                audit_model=selector, config=config, run_id=loop.run_id, execution_id=loop.execution_id, resume=True)
            result = loop.run()
        assert result['status'] == 'plan_reviewed', result
        assert typed_review_stages >= {'idea', 'method', 'proposal', 'experiment_plan'}
        assert qualified_progress_stages >= {'idea', 'method', 'proposal', 'experiment_plan'}
        assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (screened[0]['job_id'],))) == screened[0]
        assert screen_calls and [dict(r) for r in db.fetchall('SELECT * FROM calls WHERE job_id=? ORDER BY rowid',
            (screened[0]['job_id'],))] == screen_calls
        if transition:
            assert len(rejected) == 1
            assert len(wrapped) == 1
            assert db.fetchone("SELECT 1 FROM execution_processing WHERE result_json LIKE '%json-open-fenced-object/v1%'")
            assert db.fetchone("SELECT 1 FROM execution_processing WHERE json_extract(result_json,'$.protocol')=? AND status='valid'",
                               ('model-capacity-recovery/v1',))
            assert db.fetchone("SELECT 1 FROM execution_operations WHERE "
                "json_extract(prepared_json,'$.capacity_decision.budget_snapshot.observed_output_bound.protocol')=?",
                ('observed-output-bound/v1',))
        instances = [{'workspace': workspace, 'dispatcher': dispatcher}]
        verify_topic(workspace, instances)
        calls = dispatcher.dispatched
        first_author = next(i for i, d in enumerate(calls) if d['action'] == 'author_artifact')
        searches = [i for i, d in enumerate(calls) if d['parameters'].get('members')]
        assert searches and min(searches) > first_author
        members = [m for i in searches for m in calls[i]['parameters']['members']]
        assert {m['evidence_target']['atom_id'] for m in members} == {ATOMS[0]}
        from edara.framework.execution.store import has_table
        assert not has_table(db.conn, 'policy_topic_core_records') or not db.fetchone('SELECT 1 FROM policy_topic_core_records')
        assert all(len(m['queries']) == (4 if source_cap else 1) for m in members)
        if source_revision:
            recovered = [d for d in calls if d['parameters'].get('source_recovery')]
            assert len(recovered) == 1 and partial_versions
            unavailable = recovered[0]['target_version']
            assert not db.fetchone("SELECT 1 FROM research_review_bundles WHERE json_extract(packet_json,'$.target.version_id')=?", (unavailable,))
            assert db.fetchone('SELECT 1 FROM research_versions WHERE version_id=?', (unavailable,))
            assert research_scope.stage_usage(db.conn)['queries'] == (4 if source_cap else 1)
            if source_binding:
                assert recovered[0]['parameters']['source_recovery']['unavailable_dependencies'] == [
                    {'source_ref': 'statement:' + ATOMS[2], 'reason': 'technical_basis_unbound'}]
                assert not db.fetchone('SELECT 1 FROM relations WHERE statement_id=?', (ATOMS[2],))
        from edara.framework.research.reviews import get_bundle
        packets = [get_bundle(db.conn, r['bundle_id'])['packet'] for r in db.fetchall(
            'SELECT bundle_id FROM research_review_bundles ORDER BY rowid')]
        method_packets = [p for p in packets if p['target']['kind'] == 'method']
        assert method_packets
        for packet in method_packets:
            duties = packet['candidate_evidence']
            assert all(d['source_check_reuse']['bundle_id'] for d in duties['dependencies'])
            assert {d['dimension'] for d in duties['checklist']} == {'applicability', 'counterevidence'}
        assert db.fetchone('SELECT version_id FROM research_versions WHERE version_id=?', (old,))
        if not transition and not source_revision:
            assert len(obsolete_audits) == 1
            obsolete = obsolete_audits[0]
            assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (obsolete['child'],))['status'] == 'failed'
            assert dict(db.fetchone('SELECT * FROM execution_raw_responses WHERE operation_id=?', (obsolete['operation'],))) == obsolete['raw']
            receipts = db.fetchall("SELECT payload FROM events WHERE kind='scientific_work_superseded' AND reference=?", (obsolete['root'],))
            assert len(receipts) == 1 and any(j['status'] == 'blocked' for j in json.loads(receipts[0]['payload'])['prior_jobs'])
            assert db.fetchone('SELECT status FROM policy_steps WHERE policy_run_id=? AND step=-1', (loop.run_id,))['status'] == 'stale'
            assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', (obsolete['replannable_job']['job_id'],))) == obsolete['replannable_job']
        if transition:
            assert dict(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?', (parent['execution_id'],))) == frozen_parent
            assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (parked,))['status'] == 'blocked'
        before = RuntimeService(db.conn).budget()
        count = db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        repeated = PolicyLoop(workspace, selector, dispatcher, mode='fake', execute=True, budget_microusd=CAP,
            audit_model=selector, config=config, run_id=loop.run_id, resume=True).run()
        assert repeated['status'] == 'completed'
        assert RuntimeService(db.conn).budget() == before and db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == count
    finally:
        db.close()


def test_candidate_packet_retains_full_closure_and_reuses_only_exact_source_checks(harness, monkeypatch):
    from edara.framework.policy import candidate_evidence, atom_evidence
    from edara.framework.policy import topic_core_contracts
    from edara.framework.execution.store import digest
    harness.portfolio()
    version = {'payload': {'gap_id': 'g'}, 'evidence': [{'evidence_id': 'e3'}],
               'provenance': {'round_id': harness.receipt['round_id']}}
    for trace in harness.traces.values():
        trace['target_sha256'] = trace['queries'][0]['target_sha256']
    negative = {'assessment_ref': 'unselected-negative', 'evidence_id': 'negative-source',
        'actual_relation': 'contradicts', 'target_sha256': digest(atom_evidence.atom_binding(harness.db.conn, 'e2')),
        'reason': 'A recorded reversal cannot be hidden by a shorter citation list'}
    harness.traces['e2']['assessments'].append(negative)
    verified = []
    original_validate = topic_core_contracts.validate_core_review
    def validate(*args, **kwargs):
        verified.append(1)
        return original_validate(*args, **kwargs)
    monkeypatch.setattr(topic_core_contracts, 'validate_core_review', validate)
    packet = candidate_evidence.packet(harness.db.conn, version)
    assert len(verified) == 1  # All dependencies share this packet's source proof.
    assert {e['target']['atom_id'] for e in packet['dependencies']} == {'e1', 'e2', 'e3'}
    assert {c['dimension'] for c in packet['checklist']} == {'applicability', 'counterevidence'}
    assert all(e['source_check_reuse']['record_id'] for e in packet['dependencies'])
    entry = next(e for e in packet['dependencies'] if e['target']['atom_id'] == 'e2')
    assert entry['exploration']['assessments'][0]['actual_relation'] == 'contradicts'
    target = atom_evidence.atom_binding(harness.db.conn, 'e1')
    assert candidate_evidence._source_reuse(harness.db.conn, {**target, 'atom_sha256': 'changed'}, harness.receipt['round_id']) is None
    assert packet['scientific_acceptance'] is False
    packet['dependencies'][0]['source']['claim'] = 'caller mutation'
    harness.traces['e2']['assessments'].append({**negative, 'assessment_ref': 'new-negative'})
    current = candidate_evidence.packet(harness.db.conn, version)
    assert len(verified) == 2
    assert current['dependencies'][0]['source']['claim'] != 'caller mutation'
    assert len(next(e for e in current['dependencies'] if e['target']['atom_id']=='e2')['exploration']['assessments']) == 2


@pytest.mark.parametrize('verdict', ['partial', 'insufficient', 'misaligned'])
def test_candidate_scientific_negatives_are_blocking_and_not_format_repair(verdict):
    from edara.framework.research.policy import blocking_finding, PLAN_POLICY
    from edara.framework.execution.output_catalog import contract_for_call
    from edara.framework.execution.shape_recovery import specification
    from edara.framework.research.reviews import _validate_output
    criterion = 'source:e1:applicability'
    packet = {'target': {'kind': 'idea'}, 'evidence': [{'evidence_id': 'e1'}],
        'required_criteria': [criterion], 'candidate_evidence': {'protocol': 'candidate-evidence/v1',
        'checklist': [{'criterion': criterion, 'allowed_evidence_ids': ['e1']}]}}
    value = {'items': {criterion: {'verdict': verdict, 'reason': 'The hypothesis is asserted as an observed general result',
             'evidence_ids': ['e1'], 'required_changes': ['State the testable hypothesis and its actual source limits']}}}
    contract = contract_for_call('research_reviewer', json.dumps({'packet': packet, 'criteria': [criterion]}))
    assert not specification(value, contract)
    assert _validate_output(value, [criterion], packet, arbiter=False)['items'][criterion]['verdict'] == verdict
    assert blocking_finding('idea', criterion, verdict, PLAN_POLICY, packet)


def test_candidate_pass_requires_own_source_reference_and_all_criteria():
    from edara.framework.research.reviews import _validate_output
    criterion = 'source:e1:counterevidence'
    packet = {'evidence': [{'evidence_id': 'e1'}, {'evidence_id': 'e2'}],
        'candidate_evidence': {'checklist': [{'criterion': criterion, 'allowed_evidence_ids': ['e1']}]}}
    for refs in ([], ['e2']):
        value = {'items': {criterion: {'verdict': 'pass', 'reason': 'A source check', 'evidence_ids': refs, 'required_changes': []}}}
        with pytest.raises(FrameworkError):
            _validate_output(value, [criterion], packet, arbiter=False)
    with pytest.raises(FrameworkError):
        _validate_output({'items': {}}, [criterion], packet, arbiter=False)


def test_legacy_failure_counters_follow_the_original_parent_without_blocking_other_candidates(tmp_path, monkeypatch):
    from edara.framework.p1a.db import Database
    from edara.framework.policy.db import ensure_schema
    from edara.framework.execution.context import execution_scope, job_scope
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.policy import failure_recovery as recovery
    db = Database(tmp_path/'research.db')
    ensure_schema(db)
    decision = {'action': 'author_artifact', 'artifact_kind': 'method', 'parent_versions': ['candidate-a']}
    view = {'topic_core': {'round_id': 'same-round'},
            'research': {'artifacts': [{'version_id': 'candidate-a'}, {'version_id': 'candidate-b'}]}}
    subject = recovery.subject
    original = None
    for number in (1, 2, 3):
        with execution_scope(db, kind='fixture', budget_microusd=100_000):
            job = start_job(db, kind='fixture', phase='fixture', payload={'attempt': number})
            step = 'step-' + str(number)
            db.execute('INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,'
                'observation_json,action,decision_json,action_job_id,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (step, 'fixture', number, step, 'fixture', json.dumps(view), 'author_artifact', json.dumps(decision), job, 'running', 'fixture'))
            db.conn.commit()
            with job_scope(db, job), monkeypatch.context() as legacy:
                if number == 1:
                    legacy.setattr(recovery, 'subject', lambda value: {**subject(value), 'targets': []})
                failure = recovery.capture(db.conn, decision, view,
                    FrameworkError('fixture-fields', 'Incomplete draft', classification='task_contract'), job_id=job, step_id=step)
            assert failure['model_rounds_used'] == min(number, 2)
            if number == 1:
                original = db.fetchone("SELECT result_json FROM execution_commands WHERE kind='task_failure'")['result_json']
        db.close()
        db = Database(tmp_path/'research.db')
    view['task_failures'] = recovery.current(db.conn, view)
    assert recovery.blocked(view, 'author_artifact', 'method', ['candidate-a'])
    assert not recovery.blocked(view, 'author_artifact', 'method', ['candidate-b'])
    assert db.fetchone("SELECT result_json FROM execution_commands WHERE kind='task_failure' ORDER BY rowid LIMIT 1")['result_json'] == original
    db.close()


def test_captured_client_reuses_original_response_without_a_send_path(tmp_path, monkeypatch):
    from edara.framework.p1a.db import Database
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.output import CapturedOutputClient
    from edara.framework.policy.entrypoints import finish_job
    from tests.framework.test_execution_operations import _prepare, _raw, _job
    db = Database(tmp_path/'research.db')
    try:
        with execution_scope(db, kind='fixture', budget_microusd=100_000):
            operations, prepared = _prepare(db)
            claim = operations.claim('op-1', job_id='job-1')
            operations.capture_raw('op-1', claim['attempt_number'], _raw(prepared))
            operations.process_saved('op-1')
            finish_job(db, 'job-1', status='blocked', error='Paused after paid response')
        original = dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', ('job-1',)))
        before = RuntimeService(db.conn).budget()
        monkeypatch.setattr('edara.framework.providers.live.send_raw', lambda *args, **kwargs: pytest.fail('Unexpected send'))
        with execution_scope(db, kind='fixture', budget_microusd=100_000):
            _job(db, 'local-consumer')
            client = CapturedOutputClient(db, 'op-1')
            for _ in range(2):
                assert client.complete_json('system', 'user', job_id='local-consumer', kind='fixture') == {'answer': 'fixture'}
            with pytest.raises(FrameworkError, match='exact captured request'):
                client.complete_json('changed', 'user', job_id='local-consumer', kind='fixture')
        assert RuntimeService(db.conn).budget() == before
        assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?', ('job-1',))) == original
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == 1
        assert db.fetchone('SELECT COUNT(*) n FROM execution_continuations')['n'] == 1
    finally:
        db.close()


@pytest.mark.parametrize('classification,expected', [('state_changed', 'observe_and_choose'),
    ('source_unavailable', 'alternate_source'), ('science', 'revise_research'),
    ('output_contract', 'bounded_replan'), ('unknown_new_failure', 'isolate_and_replan')])
def test_task_recovery_uses_failure_category_without_new_error_code_whitelist(classification, expected):
    from edara.framework.policy.failure_recovery import classify
    error = FrameworkError('never_registered_before', 'Diagnostic text', classification=classification)
    assert classify(error, effects='recorded')['next_action'] == expected
    assert classify(error, effects='unknown')['next_action'] == 'pause_for_reconciliation'


@pytest.mark.parametrize('stop_reason', ['recover_original_round','round_limit','read_limit','no_new_facts'])
def test_batch_schema_excludes_the_same_blocked_needs_as_single_actions(research, stop_reason):
    from tests.framework.test_policy_offers import view
    from edara.framework.policy.atom_evidence import atom_binding, limits, make_target
    db, _, _ = research
    target = make_target(atom_binding(db.conn,'e1'), 'support', 'The original scientific scope', limits())
    observation = view(research)
    observation.update(task_constraint_protocol='mainline-task/v3',
        research_scope=research_scope.for_policy(research_scope.focused(),POLICY),
        atom_evidence_targets=[atom_binding(db.conn,'e1')], atom_evidence_limits=limits(),
        atom_evidence_needs=[{'need_id':target['need_id'],'target':target,'stop_reason':stop_reason,'queries':1}],
        core_evidence_budget={'stage':{'queries':1},'usage':{'e1':dict(queries=1,rounds=1,evaluations=0,latest_verdict=None)}})
    offer = next(o for o in offers_from_view(observation) if o.operation=='atom_evidence_batch')
    allowed = offer.parameters['targets'][0]
    assert allowed['existing_needs']==[] and 'support' not in allowed['available_needs']
    alias = next(k for k,v in offer.catalog.items() if v['id']=='e1')
    member = {'target_ref':alias,'problem_refs':[],'requested_need':'support','queries':['one query'],
        'max_results':2,'search_scope':target['search_scope'],'approach':'Read the actual source',
        'expected_information':'A bounded independently assessed relation'}
    assert not Draft202012Validator(offer.task_schema).is_valid({'members':[member]})
    with pytest.raises(FrameworkError):
        offer_to_decision(offer,{'offer_id':offer.offer_id,'reason':'Use the already pending need','research_task':{'members':[member]}})
    member['requested_need']='boundary'
    assert Draft202012Validator(offer.task_schema).is_valid({'members':[member]})
    assert offer_to_decision(offer,{'offer_id':offer.offer_id,'reason':'Explore a remaining scientific need','research_task':{'members':[member]}}).parameters['members'][0]['evidence_target']['requested_need']=='boundary'
    observation['research_scope'] = None
    single = [o for o in offers_from_view(observation) if o.operation=='atom_evidence' and o.parameters.get('evidence_target')]
    assert len(single)==1 and not single[0].enabled and stop_reason in single[0].blocking_reasons
