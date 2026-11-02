"""Completed research may retain named fees during separately authorized preparation."""
from copy import deepcopy

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.retained_liabilities import PREPARATION_HANDOFF, preview
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.science import PolicyScienceService
from tests.framework.test_preparation_loop import prepare_authority
from tests.framework.test_research_versions import research
from tests.framework.test_retained_liabilities import (
    captured_rejection, authorized_config, liability_rows, pending_zero_cost_operation,
)


def completed_preparation(research):
    db, _, _ = research
    from edara.framework.policy.db import ensure_schema
    ensure_schema(db)
    old = captured_rejection(db)
    experiments, plan, _ = prepare_authority(research)
    config = authorized_config(db, old['execution_id'], old['operation_id'])
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', source='cli', config=config, budget_microusd=1_000_000) as parent:
        pass
    # Offline fixture of a delivered Policy; the Plan above was independently
    # reviewed through ordinary fixture Review services, never accepted by this row.
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
               ('delivered', 'fixture', 'fake', 'fixture', 1, 1_000_000, parent['config_sha256'], 'plan_reviewed', 'fixture', parent['execution_id']))
    db.conn.commit()
    science = PolicyScienceService(db.conn)
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode':'local'}) as authorization:
        result = experiments.authorize({'job_id':authorization['execution_id'], 'scope':'preparation',
            'expected_plan_version':plan['version_id'], 'expected_mandate_version':science.mandate()['mandate_version'],
            'idempotency_key':'completed-handoff-authority', 'reason':'Prepare the reviewed Plan while retaining fees'})
    frozen = {'mode':'fake', 'authorization_scope':'preparation',
        'retained_billing_liabilities': deepcopy(config['retained_billing_liabilities']),
        PREPARATION_HANDOFF: {'protocol':'reviewed-preparation-handoff/v1',
            'expected_control_revision':parent['control_revision'], 'predecessor_execution_id':parent['execution_id'],
            'predecessor_config_sha256':parent['config_sha256'], 'mandate_version':result['mandate_version'],
            'plan_version_id':plan['version_id']}}
    command = {'kind':'experiment', 'request':{'action':'prepare_resources','plan_version_id':plan['version_id']}}
    return db, old, parent, frozen, command


def test_completed_handoff_is_idempotent_and_preserves_history_and_holds(research):
    db, old, parent, config, command = completed_preparation(research)
    runtime = RuntimeService(db.conn)
    before = runtime.budget()
    assert preview(db.conn, config)['valid']
    args = dict(idempotency_key='preparation-handoff', source='human', budget_microusd=before['available_microusd'], config=config)
    result = runtime.submit(command, **args)
    assert runtime.submit(command, **args)['execution_id'] == result['execution_id']
    assert runtime.budget() == before
    assert liability_rows(db.conn, old['operation_id']) == old['rows']
    assert runtime.get_execution(parent['execution_id'])['status'] == 'completed'


@pytest.mark.parametrize('change', ['wrong_plan','wrong_parent_hash','discount_hold','execution_scope','wrong_round','unknown_field'])
def test_handoff_rejects_changed_binding_before_submission(research, change):
    db, old, _, config, command = completed_preparation(research)
    if change == 'wrong_plan':config[PREPARATION_HANDOFF]['plan_version_id'] = 'foreign'
    if change == 'wrong_parent_hash':config[PREPARATION_HANDOFF]['predecessor_config_sha256'] = 'a'*64
    if change == 'discount_hold':config['retained_billing_liabilities']['operations'][0]['held_microusd'] = 0
    if change == 'execution_scope':config['authorization_scope'] = 'execution'
    if change == 'wrong_round':config['round_id'] = 'round-foreign'
    if change == 'unknown_field':config[PREPARATION_HANDOFF]['allow_all_unknown'] = True
    n = db.fetchone('SELECT count(*) n FROM execution_state')['n']
    with pytest.raises(FrameworkError):
        RuntimeService(db.conn).submit(command,idempotency_key='invalid-handoff',source='human',config=config)
    assert db.fetchone('SELECT count(*) n FROM execution_state')['n'] == n
    assert liability_rows(db.conn, old['operation_id']) == old['rows']


@pytest.mark.parametrize('action', ['execute_experiment','analyze_result','handoff_writing'])
def test_preparation_handoff_never_grants_experimental_calls(research, action):
    db, _, _, config, command = completed_preparation(research)
    command['request']['action'] = action
    with pytest.raises(FrameworkError):
        RuntimeService(db.conn).submit(command,idempotency_key='not-preparation',source='human',config=config)


def test_unrelated_unknown_remains_blocking(research):
    db, old, _, config, _ = completed_preparation(research)
    other = pending_zero_cost_operation(db,kind='billing')
    outcome = preview(db.conn,config)
    assert not outcome['valid']
    assert any(x.get('operation_id') == other for x in outcome['blocking_reasons'])
    assert liability_rows(db.conn,old['operation_id']) == old['rows']


def delivered_route(research, *, historical_isolation=False):
    from edara.framework.policy.db import ensure_schema
    from edara.framework.policy import research_tree as tree
    from tests.framework.test_research_plan_tree import authorized, chain, report
    from tests.framework.test_research_versions import approve
    db, svc, _ = research
    ensure_schema(db)
    with authorized(research) as (_, _, contract, science, _, parent):
        plan, _ = chain(db, svc, contract, science)
        approve(db, svc, plan)
        if historical_isolation:
            from edara.framework.execution.context import job_scope
            from edara.framework.policy.failure_recovery import capture
            from edara.framework.policy.research_observation import snapshot
            from tests.framework.test_experiment_effects import job
            view = snapshot(db.conn)
            identity = job(db, 'historical-isolated-research-task')
            with job_scope(db, identity):
                capture(db.conn, {'action':'organize_evidence', 'parameters':{'core_operation':'legacy_unused'}},
                        view, RuntimeError('Historical isolated task'), job_id=identity)
        conclusion = science.conclude(report(science, plan))
        tree.complete(db.conn, conclusion)
    db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,max_steps,budget_microusd,config_sha256,status,started_at,execution_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        ('delivered-route', 'fixture', 'fake', 'fixture', 1, 1_000_000, parent['config_sha256'], 'plan_reviewed', 'fixture', parent['execution_id']))
    db.conn.commit()
    original_cursor = tree.current_cursor(db.conn)
    original_config = db.fetchone('SELECT data_json FROM policy_research_tree_config')['data_json']
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode':'local'}) as authorization:
        science.authorize_experiments(job_id=authorization['execution_id'], scope='preparation',
            expected_plan_version=plan['version_id'], expected_mandate_version=science.mandate()['mandate_version'],
            idempotency_key='route-preparation-authority', reason='Continue preparation of the delivered Plan')
    from tests.framework.test_preparation_loop import config
    from edara.framework.experiments.responsibility import POLICY
    cfg = {**parent['config'], **config()}
    cfg['preparation']['responsibility_policy'] = POLICY
    return db, science, parent, plan, cfg, original_cursor, original_config


def test_policy_handoff_appends_stage_without_rewriting_terminal_or_reviews(research):
    from edara.framework.policy import preparation_handoff as handoff, research_tree as tree
    db, science, parent, plan, cfg, cursor, original_config = delivered_route(research)
    originals = {t:[dict(r) for r in db.fetchall('SELECT * FROM '+t)] for t in
                 ('research_versions','research_review_bundles','research_review_attempts','calls','policy_science_conclusions')}
    budget = RuntimeService(db.conn).budget()
    changes = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    try:
        proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
        assert db.conn.total_changes == changes
    finally:
        db.conn.execute('PRAGMA query_only=OFF')
    successor = handoff.apply(db.conn, proposed, idempotency_key='stage-handoff')
    assert handoff.apply(db.conn, proposed, idempotency_key='stage-handoff')['execution_id'] == successor['execution_id']
    assert RuntimeService(db.conn).get_execution(parent['execution_id'])['status'] == 'completed'
    assert RuntimeService(db.conn).budget() == budget
    assert db.fetchone('SELECT data_json FROM policy_research_tree_config')['data_json'] == original_config
    state = tree.view(db.conn)
    assert state['status'] == 'active' and state['completion_target'] == 'preparation_ready'
    assert state['events'][-1]['previous_cursor'] == cursor
    assert science.mandate()['preparation_plan_version_id'] == plan['version_id']
    assert science.mandate()['authorization_scope'] == 'research_preparation'
    assert 'execute_experiment' not in science.mandate()['allowed_actions']
    assert tree.configuration(db.conn)['execution_id'] == successor['execution_id']
    for table, before in originals.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM '+table)] == before
    with pytest.raises(FrameworkError):
        handoff.apply(db.conn, proposed, idempotency_key='duplicate-worker')


@pytest.mark.parametrize('historical_isolation',[False,True])
def test_new_policy_dispatches_preparation_and_sends_missing_design_back_to_designer(research,historical_isolation):
    from edara.framework.policy import preparation_handoff as handoff
    from tests.framework.test_policy_research_loop import ControlledPolicyLoop, ObservingPolicy, TracingDispatcher
    from tests.framework.test_preparation_loop import JSONClient
    db, science, parent, plan, cfg, _, _ = delivered_route(research,historical_isolation=historical_isolation)
    cfg.update(author_review_routing='author-review/v1', scheduling_policy='continuous/v1',
               budget_microusd=100_000, allow_new_version=True, execute=True)
    proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
    successor = handoff.apply(db.conn, proposed, idempotency_key='dispatch-stage')
    author = JSONClient(db, {'action':'needs_design', 'reason':'Choose a concrete resource-compatible design',
        'design_task':{'question':'Bind the missing scientific design to actual resources', 'required_outputs':['Reviewed design binding']}})
    unexpected = JSONClient(db, lambda _: pytest.fail('No verification or subject call is required for a design request'))
    dispatcher = TracingDispatcher(db.path.parent, mode='fake', experiment_clients={
        'implementation':author, 'reference_analyst':unexpected, 'implementation_verifier':unexpected})
    policy = ObservingPolicy(lambda _: pytest.fail('The qualified Plan should route directly to preparation'))
    loop = ControlledPolicyLoop(db.path.parent, policy, dispatcher, mode='fake', max_steps=1,
        run_id=proposed['command']['policy_run_id'], execution_id=successor['execution_id'],
        execute=True, budget_microusd=100_000, config=proposed['config'], audit_model=policy)
    result = loop.run()
    step = db.fetchone('SELECT action,status,result_json FROM policy_steps WHERE policy_run_id=?', (loop.run_id,))
    assert step and step['action'] == 'implement_experiment', (result, step)
    assert step['status'] == 'done', (result, step)
    assert len(author.requests) == 1 and not policy.observations
    import json
    assert json.loads(step['result_json'])['status'] == 'needs_design'
    assert not db.fetchone('SELECT 1 FROM policy_science_requests')
    assert RuntimeService(db.conn).get_execution(parent['execution_id'])['status'] == 'completed'
    assert science.research.eligibility(plan['version_id'])['qualification'] == 'eligible'
    if historical_isolation:
        assert db.fetchone("SELECT 1 FROM execution_commands WHERE kind='task_failure'")


def test_stale_plan_between_preview_and_apply_does_not_create_a_successor(research):
    from edara.framework.policy import preparation_handoff as handoff, research_tree as tree
    from edara.framework.research.models import VersionRequest
    db, science, parent, plan, cfg, cursor, _ = delivered_route(research)
    proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
    science.research.create_version(VersionRequest(artifact_id=plan['artifact_id'], kind='experiment_plan',
        expected_head=plan['version_id'], topic_contract_version=plan['topic_contract_version'],
        dependency_version_ids=tuple(x['version_id'] for x in plan['dependencies']),
        payload={**plan['payload'], 'objective':'Changed prospective scientific design',
                 'mandate_version':science.mandate()['mandate_version']},
        reason='New scientific design requires independent review', idempotency_key='changed-before-handoff',
        execution_context={'source':'test','actor':'author'}))
    count = db.fetchone('SELECT COUNT(*) n FROM execution_state')['n']
    with pytest.raises(FrameworkError):
        handoff.apply(db.conn, proposed, idempotency_key='stale-preview')
    assert db.fetchone('SELECT COUNT(*) n FROM execution_state')['n'] == count
    assert tree.current_cursor(db.conn) == cursor


def test_stage_rubric_adoption_invalidates_a_pending_preparation_handoff(research):
    from edara.framework.policy import preparation_handoff as handoff, research_tree as tree
    from edara.framework.research import rubrics
    from tests.framework.test_stage_rubrics import adopt
    db, science, parent, plan, cfg, cursor, _ = delivered_route(research)
    proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
    historical = {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] for table in
        ('research_versions', 'research_review_bundles', 'research_review_attempts', 'calls')}
    runtime = RuntimeService(db.conn)
    budget = runtime.budget()
    count = db.fetchone('SELECT count(*) n FROM execution_state')['n']
    adopt(science.research, key='adopt-stage-duties-before-handoff', protocol=rubrics.PROTOCOL)
    assert science.research.eligibility(plan['version_id'])['qualification'] != 'eligible'
    with pytest.raises(FrameworkError) as rejected:
        handoff.apply(db.conn, proposed, idempotency_key='obsolete-stage-review')
    assert rejected.value.code == 'preparation_handoff_invalid'
    assert db.fetchone('SELECT count(*) n FROM execution_state')['n'] == count
    assert tree.current_cursor(db.conn) == cursor
    assert runtime.get_execution(parent['execution_id'])['status'] == 'completed'
    assert runtime.budget() == budget
    for table, before in historical.items():
        assert [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] == before


def test_preparation_reuses_proofs_only_inside_one_current_plan_check(research, monkeypatch):
    from edara.framework.policy import preparation_handoff as handoff
    from edara.framework.experiments.service import ExperimentService
    from edara.framework.execution.context import inherited_execution_context, database_path
    from edara.framework.research import reviews
    from edara.framework.research.models import VersionRequest
    db, science, parent, plan, cfg, _, _ = delivered_route(research)
    successor = handoff.apply(db.conn, handoff.preview(db.conn, parent['execution_id'], cfg,
        budget_microusd=100_000), idempotency_key='read-phase-handoff')
    checks = []
    original = reviews._receipt_problem
    def counted(*args, **kwargs):
        checks.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(reviews, '_receipt_problem', counted)
    experiments = ExperimentService(db.conn)
    mandate = science.mandate()['mandate_version']
    before = db.conn.total_changes
    with inherited_execution_context({'database':database_path(db.conn), 'execution_id':successor['execution_id']}):
        unshared = ExperimentService._check_plan.__wrapped__(experiments, plan['version_id'], mandate,
            action='implement_experiment')
        baseline = len(checks)
        checks.clear()
        shared = experiments._check_plan(plan['version_id'], mandate, action='implement_experiment')
        assert shared == unshared and 0 < len(checks) < baseline
        assert not db.conn.in_transaction and db.conn.total_changes == before
        checks.clear()
        assert experiments._check_plan(plan['version_id'], mandate, action='implement_experiment') == shared
        assert checks  # A new read phase rechecks the original receipts.
    science.research.create_version(VersionRequest(artifact_id=plan['artifact_id'], kind='experiment_plan',
        expected_head=plan['version_id'], topic_contract_version=plan['topic_contract_version'],
        dependency_version_ids=tuple(x['version_id'] for x in plan['dependencies']),
        payload={**plan['payload'], 'objective':'New design invalidates the prior preparation check',
                 'mandate_version':mandate}, reason='New scientific design',
        idempotency_key='replace-between-read-phases', execution_context={'source':'test','actor':'author'}))
    with inherited_execution_context({'database':database_path(db.conn), 'execution_id':successor['execution_id']}):
        with pytest.raises(FrameworkError, match='no longer current'):
            experiments._check_plan(plan['version_id'], mandate, action='implement_experiment')
        assert not db.conn.in_transaction


def test_system_preparation_admits_exact_resource_facts_before_asking_for_design(research, tmp_path):
    import hashlib
    from tests.framework.test_preparation_loop import config, JSONClient, job
    from edara.framework.experiments.responsibility import POLICY
    db, _, _ = research
    experiments, plan, mandate = prepare_authority(research)
    raw = b'{"compute_available":false,"pricing_confirmed":true}'
    facts = tmp_path / 'resource-facts.json'
    facts.write_bytes(raw)
    cfg = config()
    cfg['preparation']['responsibility_policy'] = POLICY
    cfg['resource_grants'] = [{'kind':'local','path':str(facts),'sha256':hashlib.sha256(raw).hexdigest(),
        'visibility':['worker'], 'max_bytes':1024, 'media_type':'application/json', 'license_basis':'User-authorized resource facts'}]
    def choose(packet):
        material = next(x for x in packet['resource_inventory']['entries'] if x.get('sha256') == hashlib.sha256(raw).hexdigest())
        assert material['authorized'] and material['available']
        assert material['visibility'] == ['worker']
        return {'action':'needs_design','reason':'Use the actual bound resource facts',
            'design_task':{'question':'Choose a feasible resource-compatible design','required_outputs':['Reviewed binding']}}
    author = JSONClient(db, choose)
    with execution_scope(db, kind='experiment', config=cfg, budget_microusd=100_000):
        identity = job(db)
        request = {'job_id':identity,'plan_version_id':plan['version_id'],'mandate_version':mandate['mandate_version'],
            'idempotency_key':'resource-facts-first','reason':'Prepare from actual available resources'}
        result = experiments.implement(request, author)
        assert result['status'] == 'needs_design'
        effects = [dict(r) for r in db.fetchall('SELECT * FROM execution_effects')]
        attempts = db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']
        replay = experiments.implement(request, author)
        assert replay == result and len(author.requests) == 1
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_effects')] == effects
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n'] == attempts


@pytest.mark.parametrize('broken_edge', [False, True])
@pytest.mark.parametrize('execution_authorization', [False, True])
def test_search_receipt_walker_handles_alternating_human_and_program_edges(tmp_path, broken_edge, execution_authorization):
    """Exercise the proof walker with saved search, not a fabricated completion flag."""
    import json
    from edara.framework.execution.store import digest
    from edara.framework.policy.run_requirements import completion
    from tests.framework.test_policy_offer_integration import prepare
    from tests.framework.test_policy_run_requirements import NoHits, choose
    from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
    from tests.framework.test_research_plan_tree import PLAN_CONFIG
    db, _, _ = prepare(tmp_path, with_source=False, require_supplementary_search=True)
    try:
        run_policy(db, ObservingPolicy(choose), steps=1, policy_config=PLAN_CONFIG, scout_search=NoHits())
        science = PolicyScienceService(db.conn)
        origin = science.mandate()
        original = completion(db.conn, origin, mode='fake')
        assert original['search_completed']

        def body(value):
            return {k:v for k,v in value.items() if k not in {'mandate_version','version_id','previous_version','created_at'}}

        # These exact receipt fixtures test ordering only. They do not create or
        # approve any scientific version; live stage admission is tested above.
        def program(key):
            parent = science.mandate()
            with execution_scope(db, kind='policy', source='cli', config=PLAN_CONFIG) as execution:
                desired = {'plan_proposal_version_id':'fixture-proposal-'+key, 'preparation_plan_version_id':None}
                request = {'scope':'research_plan','execution_id':execution['execution_id'],
                    'config_sha256':execution['config_sha256'],'previous_mandate_version':parent['mandate_version'],
                    'topic_contract_version':parent['topic_contract_version'],'active_path_revision':0,'desired':desired}
                identity = 'research-plan-handoff:' + digest(request)
                mandate = science._save_mandate({**body(parent), **desired,
                    'program_handoff':{'protocol':'research-plan-handoff/v1','previous_mandate_version':parent['mandate_version'],
                        'execution_id':execution['execution_id'],'config_sha256':execution['config_sha256'],
                        'active_path_revision':0,'command_idempotency_key':identity}}, parent['mandate_version'])
                science._receipt(identity, request, {**request,'mandate_version':mandate['mandate_version'],
                    'budget_granted':False,'execution_authorized':False})
            return mandate

        first = program('first')
        with execution_scope(db, kind='experiment_authorize', source='human', config={'mode':'local'}) as auth:
            policy = body(first)
            policy.pop('program_handoff', None)
            policy.update(target_stage='experiment_plan', authorization={'source':'human','scope':'preparation',
                'execution_id':auth['execution_id'],'job_id':auth['execution_id'],
                'command_idempotency_key':'missing' if broken_edge else 'human-proof',
                'search_requirement_reuse':{'mandate_version':first['mandate_version'],
                    'topic_contract_version':first['topic_contract_version'],
                    'proposal_version_id':first['plan_proposal_version_id']}})
            human = science._save_mandate(policy, first['mandate_version'])
            science._receipt('human-proof', {'fixture':'authorized scope transition'},
                {'scope':'preparation','mandate_version':human['mandate_version'],'job_id':auth['execution_id']})
        program('last')
        if execution_authorization:
            with execution_scope(db, kind='experiment_authorize', source='human', config={'mode':'local'}) as auth:
                science.authorize_experiments(scope='execution', expected_mandate_version=science.mandate()['mandate_version'],
                    job_id=auth['execution_id'], idempotency_key='execution-authorization-proof',
                    reason='Test the next explicit scope without running any experiment')
        before = db.conn.total_changes
        result = completion(db.conn, science.mandate(), mode='fake')
        assert db.conn.total_changes == before
        if broken_edge:
            assert not result['search_completed']
            assert result['blocking_reasons'] == ['search_requirement_reuse_invalid']
        else:
            assert result['search_completed']
            assert result['requirement_origin']['mandate_version'] == origin['mandate_version']
            assert [x['job_id'] for x in result['searches']] == [x['job_id'] for x in original['searches']]
    finally:
        db.close()
