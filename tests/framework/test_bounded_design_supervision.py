"""Failures from live diagnosis, reproduced without paid providers or run data."""
import json
import sqlite3

import pytest

from edara.framework.policy.failure_recovery import subject, blocked
from edara.framework.policy.offers import independent_output_work
from edara.framework.policy.supervision import mandatory_failure
from edara.framework.research.design_oversight import novelty_search_count


def view():
    return {
        'mandate': {'idea_portfolio': {'supervision_protocol': 'bounded-design/v1'}},
        'research_tree': {'active_version_ids': ['idea-a']},
        'task_failures': [{'failure_id': 'failure-a', 'category': 'engineering',
            'next_action': 'isolate_and_replan',
            'task': {'action': 'review_version', 'operation': None, 'targets': ['idea-a']}}],
    }


def test_required_review_failure_does_not_allow_material_acquisition_loop():
    current = view()
    assert mandatory_failure(current)['code'] == 'mandatory_action_unavailable'
    assert independent_output_work(current) is False


def test_missing_required_action_is_engineering_but_pending_scientific_input_is_not():
    current = view()
    current['task_failures'] = []
    current['idea_portfolio'] = {'protocol': 'candidate-comparison/v2', 'candidates': [{}, {}], 'comparison_ready': True}
    current['allowed'] = [{'action': 'inspect', 'enabled': True}]
    assert mandatory_failure(current)['code'] == 'mandatory_action_missing'
    current['allowed'].append({'action': 'compare_candidates', 'enabled': False})
    assert mandatory_failure(current) is None


@pytest.mark.parametrize('category,next_action', [
    ('scientific_revision', 'revise_research'), ('source_unavailable', 'alternate_source'),
    ('state_changed', 'observe_and_choose')])
def test_normal_scientific_and_source_routes_do_not_become_engineering_stops(category, next_action):
    current = view()
    current['task_failures'][0].update(category=category, next_action=next_action)
    assert mandatory_failure(current) is None


def test_other_branch_and_legacy_configuration_are_not_silently_stopped():
    current = view()
    current['research_tree']['active_version_ids'] = ['idea-b']
    assert mandatory_failure(current) is None
    current = view()
    current['mandate']['idea_portfolio'] = {}
    assert mandatory_failure(current) is None


def test_different_candidates_and_assessment_inputs_have_distinct_failure_subjects():
    a = subject({'action': 'seek_evidence', 'parameters': {'novelty_version_id': 'idea-a'}})
    b = subject({'action': 'seek_evidence', 'parameters': {'novelty_version_id': 'idea-b'}})
    current = {'task_failures': [{'task': a, 'next_action': 'isolate_and_replan'}]}
    assert blocked(current, **{'action': a['action'], 'operation': a['operation'], 'targets': a['targets']})
    assert not blocked(current, b['action'], b['operation'], b['targets'])
    assert subject({'action': 'assess_evidence', 'parameters': {}, 'evidence_refs': ['e1'],
                    'problem_ids': ['p1']})['targets'] == ['e1', 'p1']


def test_projected_legacy_failure_scope_keeps_its_verified_original_counter_binding():
    from edara.framework.policy.failure_recovery import matching, basis
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE policy_steps(step_id TEXT,observation_json TEXT,decision_json TEXT)')
    decision = {'action': 'seek_evidence', 'parameters': {'novelty_version_id': 'idea-a'}}
    observation = {'research': {'topic_contract': {'version_id': 'contract-a'}, 'artifacts': [
        {'version_id': 'idea-a', 'payload': {'mechanism': 'Original claim'}}]}}
    old = {'action': 'seek_evidence', 'operation': None, 'targets': []}
    failure = {'task': old, 'basis': basis(observation, old), 'step_id': 'old-step', 'model_rounds_used': 2}
    conn.execute('INSERT INTO policy_steps VALUES(?,?,?)', ('old-step', json.dumps(observation), json.dumps(decision)))
    assert matching(conn, failure, observation, subject(decision))
    changed = {'research': {'topic_contract': {'version_id': 'contract-b'}, 'artifacts': observation['research']['artifacts']}}
    assert not matching(conn, failure, changed, subject(decision))
    assert failure['task'] == old and failure['model_rounds_used'] == 2
    conn.close()


def test_current_child_job_is_not_a_second_novelty_search_slot():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE jobs(job_id TEXT,parent_job_id TEXT)')
    conn.execute('CREATE TABLE policy_steps(action_job_id TEXT,decision_json TEXT,step_id TEXT,action TEXT)')
    for n in range(1, 4):
        conn.execute('INSERT INTO jobs VALUES(?,NULL)', (f'action-{n}',))
        conn.execute('INSERT INTO jobs VALUES(?,?)', (f'child-{n}', f'action-{n}'))
        conn.execute('INSERT INTO policy_steps VALUES(?,?,?,?)', (f'action-{n}',
            json.dumps({'parameters': {'novelty_lineage_id': 'lineage-a'}}), f'step-{n}', 'seek_evidence'))
        assert novelty_search_count(conn, 'lineage-a', f'child-{n}') == n - 1
    assert novelty_search_count(conn, 'lineage-a') == 3
    assert novelty_search_count(conn, 'lineage-b') == 0
    conn.close()


@pytest.mark.parametrize('kind,field', [('idea', 'mechanism'), ('method', 'steps'),
    ('proposal', 'validation'), ('experiment_plan', 'analysis')])
def test_routing_completion_is_citation_only_for_every_design_stage(kind, field):
    from copy import deepcopy
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.research.repair_routing import normalize_review_output, routing_reference_specs
    packet = {'review_routing_protocol': 'design-repair-routing/v2', 'required_criteria': ['constraints'],
        'target': {'kind': kind, 'version_id': 'current', 'payload': {field: 'A prospective definition'}},
        'upstream': [], 'topic': {'user_constraints': ['A fixed user requirement']}}
    route = {'criterion': 'constraints', 'action': 'plan_local', 'responsible_version': 'current',
        'affected_fields': [field], 'conflict_refs': ['packet:/topic/user_constraints/0'],
        'reason': 'The current definition does not satisfy the fixed requirement.',
        'epistemic_status': 'design_requirement', 'verification_stage': 'design'}
    output = {'items': {'constraints': {'verdict': 'partial', 'reason': route['reason'],
        'required_changes': ['Repair the definition.'], 'evidence_ids': []}},
        'repair_routing': {'protocol': packet['review_routing_protocol'], 'blockers': [route]}}
    with pytest.raises(FrameworkError) as caught:
        normalize_review_output(deepcopy(output), packet)
    assert caught.value.diagnostics['classification'] == 'review-reference-completion/v1'
    assert routing_reference_specs(output, packet)[0]['allowed_references'] == [f'packet:/target/payload/{field}']
    repaired = deepcopy(output)
    repaired['repair_routing']['blockers'][0]['conflict_refs'].append(f'packet:/target/payload/{field}')
    assert normalize_review_output(repaired, packet)['items'] == output['items']
    invalid = deepcopy(output)
    invalid['repair_routing']['blockers'][0]['responsible_version'] = 'unrelated'
    assert not routing_reference_specs(invalid, packet)


def test_execution_stagnation_does_not_depend_on_light_mode_audit_signals():
    from edara.framework.policy.supervision import stagnation
    records = []
    for action in ['admit_evidence', 'inspect', 'assess_evidence', 'review_version', 'seek_evidence']:
        records.append({'action': action, 'decision': {}, 'result': {'status': 'done'}, 'observation': {}})
    assert stagnation(records, {})['code'] == 'evidence_progress_unconfirmed'
    # A new stage or a genuinely completed independent Review is observable advancement.
    advanced = {'research': {'artifacts': [{'kind': 'method'}]}}
    assert stagnation(records, advanced) is None
    # Reading can fulfill an input prerequisite without creating a research artifact yet.
    assert stagnation(records, {'allowed': [{'action': 'author_artifact', 'enabled': True}]}) is None


def test_revision_and_strategy_labels_do_not_clear_the_same_unresolved_obligation():
    from edara.framework.policy.supervision import stagnation
    records = []
    for number, action in enumerate(['admit_evidence', 'assess_evidence', 'seek_evidence']):
        observation = {'research': {'artifacts': [{'kind': 'method', 'lineage_id': 'same-lineage',
            'version_id': f'changed-version-{number}', 'strategy': f'reworded-{number}'}]},
            'problems': [{'problem_id': 'same-obligation', 'status': 'unresolved'}]}
        records.append({'action': action, 'decision': {}, 'result': {'status': 'done'}, 'observation': observation})
    current = records[-1]['observation']
    assert stagnation(records, current)['code'] == 'evidence_progress_unconfirmed'
    current = {**current, 'problems': [{'problem_id': 'same-obligation', 'status': 'resolved'}]}
    assert stagnation(records, current) is None


def test_repeated_inspections_stop_but_new_pages_and_resource_waits_continue():
    from edara.framework.policy.supervision import stagnation
    records = [{'action': 'inspect', 'decision': {'target': 'collection:evidence',
        'parameters': {'cursor': '0'}}, 'result': {'page': ['same content'],
        'outcome': {'admission_id': f'admission-{i}'}}, 'observation': {}} for i in range(3)]
    assert stagnation(records, {})['code'] == 'repeated_inspection'
    from copy import deepcopy
    interleaved = deepcopy(records[0])
    interleaved['decision']['parameters']['cursor'] = 'different-page'
    assert stagnation([records[0], interleaved, records[1], interleaved, records[2]], {})['code'] == 'repeated_inspection'
    for i, record in enumerate(records):
        record['decision'] = {'target': 'collection:evidence', 'parameters': {'cursor': str(i)}}
    assert stagnation(records, {}) is None

    for record in records:
        record.update(action='seek_evidence', result={'status': 'source_unavailable'})
    assert stagnation(records, {}) is None


def test_inspection_reuses_only_an_exact_original_scientific_snapshot(tmp_path):
    from types import SimpleNamespace
    from edara.framework.p1a.db import Database
    from edara.framework.policy.actions import ResearchActions
    db = Database(tmp_path / 'research.db')
    try:
        db.execute('CREATE TABLE policy_steps(step_id TEXT,action TEXT,status TEXT,observation_sha256 TEXT,decision_json TEXT,result_json TEXT)')
        decision = {'target_version': 'idea-a', 'parameters': {}}
        cached = {'status': 'done', 'packet': {'binding': 'original'}, 'eligibility': {'qualification': 'undetermined'}}
        for identity, status, sha in [('old', 'done', 'original-state'), ('now', 'running', 'original-state')]:
            db.execute('INSERT INTO policy_steps VALUES(?,?,?,?,?,?)',
                       (identity, 'inspect', status, sha, json.dumps(decision),
                        json.dumps({**cached, 'outcome': {'admission_id': 'previous-action'}})))
        db.conn.commit()
        owner = SimpleNamespace(db=db, science=SimpleNamespace(mandate=lambda: view()['mandate']),
            dispatcher=SimpleNamespace(execution_context={'policy_step_id': 'now'}),
            research=SimpleNamespace(review_packet=lambda _: {'binding': 'new'}, eligibility=lambda _: {}))
        assert ResearchActions._inspect(owner, decision, 'read-job') == cached
        db.execute("UPDATE policy_steps SET observation_sha256='new-state' WHERE step_id='now'")
        db.conn.commit()
        assert ResearchActions._inspect(owner, decision, 'next-read')['packet']['binding'] == 'new'
    finally:
        db.close()


def test_active_author_engineering_failure_cannot_be_masked_by_material_options():
    current=view()
    current['task_failures'][0]['task']['action']='author_artifact'
    assert mandatory_failure(current)['code']=='mandatory_action_unavailable'
    assert independent_output_work(current) is False
    current['task_failures'][0]['task']['targets']=['inactive-other']
    assert mandatory_failure(current) is None


@pytest.mark.parametrize('kind', ['idea','method','proposal'])
def test_handoff_union_preserves_nested_draft_definitions(kind):
    from edara.framework.execution.output_catalog import _union, _AUTHORS, _model
    from edara.framework.execution.output_contract import OutputContract
    schema=_model(*_AUTHORS[kind])
    handoff={'type':'object','properties':{'needs_policy':{'type':'string'}},
        'required':['needs_policy'],'additionalProperties':False}
    contract=OutputContract(role='policy_author_'+kind,schema=_union([schema,handoff]),semantic_validator='test-author-contract/v1')
    assert len(contract.output_schema.get('$defs', {})) == len(schema.get('$defs', {}))


@pytest.mark.parametrize('kind,field', [('idea', 'mechanism'), ('method', 'steps'),
    ('proposal', 'validation'), ('experiment_plan', 'analysis')])
def test_current_blocker_binds_already_named_fields_without_a_second_vote(kind, field):
    from copy import deepcopy
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.research.repair_routing import DESIGN_V3, normalize_review_output
    packet = {'review_routing_protocol': DESIGN_V3, 'review_policy_version': 'research-stage/light-plan-v1',
              'required_criteria': ['constraints', 'review_output:advisory'],
              'target': {'kind': kind, 'version_id': 'current', 'payload': {field: 'Current definition'}},
              'upstream': [], 'topic': {'user_constraints': ['A fixed user requirement']}}
    opinion = {'verdict': 'partial', 'reason': 'Specific problem', 'required_changes': ['Repair the definition']}
    route = {'criterion': 'constraints', 'action': 'plan_local', 'responsible_version': 'current',
             'affected_fields': [field], 'conflict_refs': ['packet:/topic/user_constraints/0'],
             'reason': 'Specific problem', 'epistemic_status': 'design_requirement',
             'verification_stage': 'design'}
    raw = {'items': {'constraints': opinion, 'review_output:advisory': opinion},
           'repair_routing': {'protocol': DESIGN_V3, 'blockers': [route]}}
    normalized = normalize_review_output(deepcopy(raw), packet)
    assert normalized['items'] == raw['items']
    assert normalized['repair_routing']['blockers'][0]['conflict_refs'] == [
        'packet:/topic/user_constraints/0', f'packet:/target/payload/{field}']
    assert raw['repair_routing']['blockers'][0]['conflict_refs'] == ['packet:/topic/user_constraints/0']
    route['responsible_version'] = 'unknown'
    with pytest.raises(FrameworkError) as exc:
        normalize_review_output(deepcopy(raw), packet)
    assert exc.value.diagnostics['uncovered_criteria'] == ['constraints']


def test_evidence_stagnation_waits_for_consumption_and_counts_unresolved_cycles():
    from edara.framework.policy.supervision import stagnation
    current = view()
    current['mandate']['idea_portfolio']['supervision_protocol'] = 'bounded-design/v2'
    records = []

    def append(action, result, **decision):
        records.append({'action': action, 'result': result, 'observation': current,
                        'decision': {'problem_ids': ['same-obligation'], **decision}})

    for index in range(3):
        ref = f'evidence-{index}'
        append('seek_evidence', {'status': 'done'}, parameters={'queries': [f'query {index}']})
        append('admit_evidence', {'status': 'admitted', 'evidence': [{'evidence_id': ref}]})
        append('assess_evidence', {'status': 'done', 'assessments': [{'evidence_refs': [ref]}]})
        assert stagnation(records, current) is None
        append('author_artifact', {'status': 'needs_policy'}, evidence_refs=[ref], target_version=f'version-{index}')

    assert stagnation(records, current)['obligations'] == ['same-obligation']
    resolved = {**current, 'problems': [{'problem_id': 'same-obligation', 'status': 'resolved'}]}
    assert stagnation(records, resolved) is None


@pytest.mark.parametrize('binding', ['revision', 'feedback'])
def test_review_consumes_evidence_without_optional_problem_refs(binding):
    from edara.framework.policy.action_contract import ReviewTask
    from edara.framework.policy.supervision import execution_failure

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute('CREATE TABLE policy_steps(action,observation_json,decision_json,result_json,status)')

    def view_for(i, *, evidence=None, reviewed=False, resolved=False):
        identity = f'method-{i}'
        version = {'kind': 'method', 'lineage_id': 'same-method', 'version_id': identity,
                   'evidence': [{'evidence_id': evidence}] if evidence else [],
                   'eligibility': {'review_completed': reviewed}}
        problem = {'problem_id': 'open-control', 'status': 'resolved' if resolved else 'unresolved'}
        if binding == 'revision':
            version['provenance'] = {'finding_ids': ['open-control']}
        else:
            problem['feedback'] = [{'target_version': identity}]
        unrelated = {'problem_id': 'other-control', 'status': 'unresolved',
                     'feedback': [{'target_version': 'other-method'}]}
        return {'topic_core': {'round_id': 'round-a'},
                'mandate': {'idea_portfolio': {'supervision_protocol': 'bounded-design/v2'}},
                'research': {'artifacts': [version]}, 'problems': [problem, unrelated]}

    def record(action, view, decision, result, status='done'):
        conn.execute('INSERT INTO policy_steps VALUES (?,?,?,?,?)',
                     (action, json.dumps(view), json.dumps(decision), json.dumps(result), status))

    current = view_for(0, reviewed=True)
    for i in range(1, 4):
        ref = f'evidence-{i}'
        task = {'problem_ids': ['open-control'], 'evidence_refs': [ref]}
        record('assess_evidence', current, {**task, 'problem_ids': ['open-control', 'other-control']},
               {'status': 'done', 'assessments': [{'evidence_refs': [ref]}]})
        record('author_artifact', current, task,
               {'status': 'done', 'version_id': f'method-{i}', 'author_result': 'saved'})
        current = view_for(i, evidence=ref)
        assert execution_failure(conn, current) is None  # No pause before the new draft's Review.

        review = {'target_version': f'method-{i}', 'problem_ids': list(ReviewTask(purpose='Review this Method').problem_refs)}
        outcome = {'status': 'done', 'version_id': f'method-{i}', 'eligibility': {'review_completed': False}}
        record('review_version', current, review, {**outcome, 'review_status': 'unavailable'})
        assert execution_failure(conn, current) is None
        completed = {**outcome, 'review_status': 'reused', 'reused': True,
                     'eligibility': {'review_completed': True}}
        record('review_version', current, review, completed)
        assert execution_failure(conn, current) is None  # Reuse alone does not consume the cycle.
        record('review_version', current, review, {**completed, 'outcome': {'recovery_completion': {
            'bundle_id': f'review-method-{i}'}}}, status='done_recovered')
        current = view_for(i, evidence=ref, reviewed=True)

    assert execution_failure(conn, current)['obligations'] == ['open-control']
    assert execution_failure(conn, view_for(3, evidence='evidence-3', reviewed=True, resolved=True)) is None
    conn.close()


def test_technical_recovery_ready_program_review_step_is_not_blocked_by_own_failure(tmp_path, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.p1a.db import Database
    from edara.framework.policy.loop import PolicyLoop
    from edara.framework.policy.models import PolicyDecision

    db = Database(tmp_path / 'research.db')
    try:
        from edara.framework.execution.service import RuntimeService
        RuntimeService(db.conn)
        db.execute(
            'CREATE TABLE IF NOT EXISTS policy_runs(policy_run_id TEXT PRIMARY KEY,execution_id TEXT,mandate_version_id TEXT,mode TEXT,status TEXT,config_json TEXT,created_at TEXT)'
        )
        db.execute(
            'CREATE TABLE IF NOT EXISTS policy_steps(step_id TEXT PRIMARY KEY,policy_run_id TEXT,step INTEGER,status TEXT,'
            'observation_json TEXT,offer_json TEXT,selection_json TEXT,decision_json TEXT,decision_job_id TEXT,'
            'audit_json TEXT,audit_job_id TEXT,action TEXT,target TEXT,action_job_id TEXT,result_json TEXT,error TEXT,'
            'attempt INTEGER DEFAULT 0,cost_microusd INTEGER DEFAULT 0,created_at TEXT,completed_at TEXT)'
        )
        decision = PolicyDecision(
            action='review_version', target_version='rv-proposal', contract_version='c1',
            mandate_version='m1', problem_ids=['p1'], reason='Mandatory review',
        )
        obs = {
            'mandate': {'idea_portfolio': {'supervision_protocol': 'bounded-design/v2'}, 'version_id': 'm1'},
            'research_tree': {'active_version_ids': ['rv-proposal']},
            'scientific_snapshot_token': 'tok-1',
            'research': {},
            'evidence_bindings': {},
            'task_failures': [{
                'failure_id': 'task-failure:job-old',
                'category': 'engineering',
                'next_action': 'isolate_and_replan',
                'task': {'action': 'review_version', 'operation': None, 'targets': ['rv-proposal']},
            }],
        }
        db.execute("INSERT INTO policy_runs VALUES('run-1','exec-1','m1','live','paused','{}','2026-11-15T00:00:00Z')")
        db.execute(
            "INSERT INTO policy_steps(step_id,policy_run_id,step,status,observation_json,decision_json,decision_job_id,action,target,action_job_id) "
            "VALUES('step-1','run-1',1,'technical_recovery_ready',?,?,NULL,'review_version','rv-proposal','job-old')",
            (json.dumps(obs), decision.model_dump_json()),
        )
        db.conn.commit()

        class FakeScience:
            def __init__(self, conn): pass
            def initialize(self): pass
            def ensure_mandate(self, *a): pass
            def configure_research_tree(self, *a): pass
            def sync_families(self): pass
            def advance_research_tree(self): return None
            def mandate(self): return {'version_id': 'm1'}

        monkeypatch.setattr('edara.framework.policy.science.PolicyScienceService', FakeScience)
        monkeypatch.setattr('edara.framework.policy.loop.current_context', lambda conn: {'owner_token': 'tok', 'control_revision': 0})

        class StubLoop(PolicyLoop):
            def __init__(self):
                self.db = db
                self.run_id = 'run-1'
                self.execution_id = 'exec-1'
                self.mode = 'live'
                self.execute = False
                self.offer_protocol = None
                self.research_protocol = None
                self.config = {'idea_portfolio': {'supervision_protocol': 'bounded-design/v2'}}
                self.runtime = type('RT', (), {
                    'reconcile': lambda *a: None,
                    'assert_dispatch': lambda *a: None,
                    'get_execution': lambda *a: {'control_revision': 0},
                    'control': lambda *a, **kw: pytest.fail('Must not pause for own recovered failure'),
                })()
                self.dispatcher = None

            def _record_run(self): pass
            def _step_numbers(self): return [1]
            def _research_snapshot(self): return obs
            def _run_status(self, status, error=None): return {'status': status, 'error': str(error) if error else None}
            def _committed_action(self, step): return None
            def _budget(self): return {'available_microusd': 1000}
            def _update_step(self, step_id, **fields):
                sets = ', '.join(f'{k}=?' for k in fields)
                self.db.execute(f'UPDATE policy_steps SET {sets} WHERE step_id=?', (*fields.values(), step_id))

        with execution_scope(db, kind='fixture', budget_microusd=1000):
            out = StubLoop()._run_research()
        assert out['status'] == 'dry_run'
    finally:
        db.close()
