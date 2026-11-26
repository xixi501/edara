"""Completed research may retain named fees during separately authorized preparation."""
import base64
from contextlib import contextmanager
from copy import deepcopy
import json
import uuid

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_tree as tree
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.plan_revision import LOCKED_FIELDS
from edara.framework.policy.preparation_handoff import FIELD as PREPARATION_HANDOFF
from edara.framework.policy.science import PolicyScienceService
from edara.framework.providers.live import prepare_call
from edara.framework.research import rubrics
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext
from edara.framework.research.policy import LIGHT_POLICY, active_policy
from edara.framework.storage.legacy_ro_adapter import describe, preview
from tests.framework.experiment_fixture import make_version
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_preparation_loop import prepare_authority
from tests.framework.test_research_dfs import idea, method
from tests.framework.test_research_versions import approve, research

PLAN_CONFIG = {
    'mode': 'fake',
    'policy_protocol': 'research/offers-v2',
    'authorization_scope': 'research_plan',
    'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'},
}


def liability_rows(conn, operation_id):
    tables = {
        'operation': ('execution_operations', 'operation_id'),
        'attempts': ('execution_attempts', 'operation_id'),
        'raw': ('execution_raw_responses', 'operation_id'),
        'settlements': ('execution_settlements', 'operation_id'),
        'processing': ('execution_processing', 'operation_id'),
        'call': ('calls', 'call_id'),
    }
    return {
        name: [dict(r) for r in conn.execute('SELECT * FROM ' + table + ' WHERE ' + key + '=? ORDER BY rowid', (operation_id,))]
        for name, (table, key) in tables.items()
    }


def captured_rejection(db, *, budget=1_000_000, operation_id=None, config=None, free=False):
    from edara.framework.research.service import ResearchService

    profile = _profile()
    if free:
        profile = profile.model_copy(update={'pricing': profile.pricing.model_copy(update={
            'input_microusd_per_million': 0, 'output_microusd_per_million': 0, 'cached_input_microusd_per_million': 0})})
    configuration = {**PLAN_CONFIG, 'profile': profile.model_dump(mode='json'), **(config or {})}
    operation_id = operation_id or 'retained-test-' + uuid.uuid4().hex
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=configuration, budget_microusd=budget) as execution:
        science = PolicyScienceService(db.conn)
        science.initialize()
        science.ensure_mandate(ResearchService(db.conn).current_contract()['version_id'])
        science.configure_research_tree(configuration, execution['execution_id'])
        job = start_job(db, kind='policy', phase='policy', payload={'fixture': 'original rejected request'})
        prepared = prepare_call(profile, [SystemMessage(content='A fixed rejected policy request'), HumanMessage(content='Original oversized fixture input')], [], output_limit=4096)
        request = {'system': 'A fixed rejected policy request', 'user': 'Original oversized fixture input', 'prepared': prepared.model_dump(mode='json')}
        operations = OperationService(db.conn)
        operations.initialize()
        operations.prepare(operation_id, job_id=job, kind='policy_selection', profile=profile, prepared=prepared, request=request)
        operations.claim(operation_id)
        error = {'error': {'type': 'invalid_request_error', 'code': 'invalid_request_error',
            'message': "This model's maximum context length is 100 tokens. However, you requested 200 tokens. Please reduce the length of the messages or completion."}}
        raw = RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(error).encode()).decode())
        operations.capture_raw(operation_id, 1, raw)
        with pytest.raises(FrameworkError):
            operations.process_saved(operation_id)
        db.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (job,))
        db.conn.commit()
        runtime.finish(execution['execution_id'], 'failed', error='Captured context rejection; billing remains unconfirmed')
    value = describe(db.conn, operation_id)
    assert OperationService(db.conn).get(operation_id)['processing']['error_code'] == 'model_context_exceeded'
    return {
        'execution_id': execution['execution_id'], 'operation_id': operation_id, 'profile': profile,
        'prepared': prepared, 'request': request, 'held_microusd': value['held_microusd'],
        'descriptor': value, 'rows': liability_rows(db.conn, operation_id),
    }


def authorized_config(db, predecessor, operation_id, cap=1_000_000, **extra):
    return {
        **PLAN_CONFIG,
        'engineering_predecessor_execution_id': predecessor,
        'retained_billing_liabilities': {
            'protocol': 'retained-rejected-billing/v1',
            'authorization_id': 'explicit-fixture-user-authorization',
            'authorization_sha256': 'a' * 64,
            'topic_budget_limit_microusd': cap,
            'operations': [describe(db.conn, operation_id)],
        },
        **extra,
    }


def pending_zero_cost_operation(db, *, kind, round_id=None):
    profile = _profile().model_copy(update={'pricing': _profile().pricing.model_copy(update={
        'input_microusd_per_million': 0, 'output_microusd_per_million': 0, 'cached_input_microusd_per_million': 0})})
    identity = 'future-' + uuid.uuid4().hex
    with execution_scope(db, kind='pending-fixture', config={'mode': 'fake', 'profile': profile.model_dump(mode='json'),
            **({'round_id': round_id} if round_id else {})}, budget_microusd=1_000_000) as execution:
        job = start_job(db, kind='model', phase='fixture', payload={'identity': identity})
        prepared = prepare_call(profile, [SystemMessage(content='Future independent request'), HumanMessage(content=identity)], [], output_limit=100)
        request = {'system': 'Future independent request', 'user': identity, 'prepared': prepared.model_dump(mode='json')}
        ops = OperationService(db.conn)
        ops.prepare(identity, job_id=job, kind='fixture', profile=profile, prepared=prepared, request=request)
        ops.claim(identity)
        if kind == 'transport':
            ops.record_failure(identity, 1, FrameworkError('response_lost', 'Unknown delivery'))
        else:
            body = {'model': profile.model, 'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': '{"verdict":"reject"}'}}]}
            raw = RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint, body_base64=base64.b64encode(json.dumps(body).encode()).decode())
            ops.capture_raw(identity, 1, raw)
            ops.process_saved(identity)
        RuntimeService(db.conn).finish(execution['execution_id'], 'failed', error='Retained future uncertainty fixture')
    assert OperationService(db.conn).get(identity)['attempts'][0]['held_microusd'] == 0
    return identity


def _adopt(service, key='restore-canonical-rubric', *, protocol=rubrics.LEGACY_PROTOCOL):
    preview_res = service.review_policy_preview(active_policy(service.conn), rubric_policy=protocol)
    return service.apply_review_policy(
        preview_res,
        idempotency_key=key,
        execution_context=ExecutionContext(source='test', actor='explicit-human-rubric-choice'),
    )


def _plan_author_output(packet, payload):
    if packet.get('author_contract_version') not in {'experiment-plan-design/v3', 'experiment-plan-design/v4'}:
        return payload
    value = deepcopy(payload)
    value['resource_requirements'] = {'model_api': [], 'compute': [], 'access': []}
    value.pop('design_contract', None)
    if packet.get('base_version_id'):
        return {
            'base_version_id': packet['base_version_id'],
            'replacements': {k: v for k, v in value.items() if k not in LOCKED_FIELDS and v != packet['target'].get(k)},
            'reason': 'Resolve the exact independently reviewed design findings.',
        }
    return value


class _PlanAuthor(FakeStageClient):
    def response(self, packet):
        proposal = next(p for p in packet['upstream'] if p['kind'] == 'proposal')
        payload = {
            'proposal_version_id': proposal['version_id'],
            'mandate_version': packet['mandate_version'],
            'rq_ids': packet['experimental_materials']['target_rq_ids'],
            'purpose': 'feasibility',
            'objective': 'Measure the delegated prospective contrast using declared observation units.',
            'hypothesis': 'The declared comparison changes the observed outcome.',
            'alternative_explanations': ['An allocation imbalance explains the contrast.'],
            'conditions': ['baseline', 'candidate'],
            'falsification': 'No difference across the declared paired units.',
            'independent_unit': 'case',
            'sampling_plan': 'Use every predeclared case exactly once per condition.',
            'sample_size_rationale': 'Two controlled cases test feasibility without a population claim.',
            'units': ['case-a', 'case-b'],
            'randomization': 'A fixed disclosed seed assigns order.',
            'seeds': [41],
            'protocol': [{'node_id': 'contrast', 'kind': 'compute', 'purpose': 'Compute the declared contrast.'}],
            'data': [],
            'analysis': {
                'estimand': 'The mean paired contrast over the declared cases.',
                'metrics': ['mean_contrast'],
                'independent_unit': 'case',
                'aggregation': 'Mean paired difference.',
                'missing_rule': 'error',
                'exclusion_rules': [],
                'uncertainty_method': 'Report both case outcomes.',
                'interpretation_rules': ['Feasibility supports no population-level conclusion.'],
            },
            'resource_requirements': {'backend': 'fixture', 'timeout_seconds': 5},
            'stop_conditions': ['Stop at the declared time bound or malformed output.'],
            'decision_rules': ['A failed known-answer check requires technical investigation.'],
            'limitations': ['This is a bounded engineering fixture, not scientific validation.'],
        }
        return _plan_author_output(packet, payload)


@contextmanager
def authorized(research, *, required=False):
    db, service, contract = research
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key='bootstrap-light',
        execution_context={'source': 'test', 'actor': 'bootstrap'},
    )
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'], require_supplementary_search=required)
    with execution_scope(db, kind='policy', config=PLAN_CONFIG, budget_microusd=1_000_000) as execution:
        mandate = science.configure_research_tree(PLAN_CONFIG, execution['execution_id'])
        yield db, service, contract, science, mandate, execution


def chain(db, service, contract, science):
    preferred = idea(service, contract, 'preferred')
    sibling = idea(service, contract, 'untouched')
    tree.sync(db.conn)
    tree.activate(
        db.conn,
        preferred['version_id'],
        reason='Prioritize one scientific route',
        priority=[preferred['version_id'], sibling['version_id']],
        idempotency_key='focus',
    )
    approve(db, service, preferred)
    chosen = method(service, contract, preferred, 'method')
    approve(db, service, chosen)
    proposal = make_version(
        service,
        contract,
        'proposal',
        {
            'title': 'A prospective bounded comparison',
            'problem': 'The contrast has not been measured.',
            'gap': 'No controlled comparison exists.',
            'idea': 'Measure the declared contrast.',
            'method': ['Measure each independent unit.'],
            'validation': ['Report every declared observation.'],
            'rq_coverage': {'rq-1': 'direct'},
        },
        [chosen['version_id']],
    )
    approve(db, service, proposal)
    science.advance_research_tree()
    payload = _PlanAuthor(db).response(
        {
            'upstream': [proposal],
            'mandate_version': science.mandate()['mandate_version'],
            'author_contract_version': 'experiment-plan-design/v4',
            'experimental_materials': {'target_rq_ids': ['rq-1']},
        }
    )
    plan = make_version(service, contract, 'experiment_plan', payload, [proposal['version_id']])
    science.advance_research_tree()
    return plan, sibling


def report(science, plan):
    return {
        'status': 'plan_reviewed',
        'version_id': plan['version_id'],
        'mandate_version': science.mandate()['mandate_version'],
        'reason': 'The exact Plan was independently qualified.',
        'scope': 'Only the prospective design and its independent Review; no implementation or empirical result.',
        'idempotency_key': 'finish-plan',
    }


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
    from edara.framework.execution.store import canonical, digest, transaction
    from edara.framework.p1a.db import now
    from edara.framework.policy.db import ensure_schema
    from edara.framework.policy import research_tree as tree
    db, svc, _ = research
    ensure_schema(db)
    with authorized(research) as (_, _, contract, science, _, parent):
        plan, _ = chain(db, svc, contract, science)
        approve(db, svc, plan)
        if historical_isolation:
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                    (
                        'task-failure-isolated',
                        digest({'isolated': True}),
                        'task_failure',
                        parent['execution_id'],
                        canonical({'isolated': True, 'error': 'Historical isolated task'}),
                        now(),
                    ),
                )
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
    from edara.framework.execution.context import inherited_execution_context, database_path
    from edara.framework.experiments.service import ExperimentService
    from edara.framework.policy import preparation_handoff as handoff
    from tests.framework.test_preparation_loop import JSONClient
    db, science, parent, plan, cfg, _, _ = delivered_route(research,historical_isolation=historical_isolation)
    cfg.update(author_review_routing='author-review/v1', scheduling_policy='continuous/v1',
               budget_microusd=100_000, allow_new_version=True, execute=True)
    proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
    successor = handoff.apply(db.conn, proposed, idempotency_key='dispatch-stage')
    author = JSONClient(db, {'action':'needs_design', 'reason':'Choose a concrete resource-compatible design',
        'design_task':{'question':'Bind the missing scientific design to actual resources', 'required_outputs':['Reviewed design binding']}})
    unexpected = JSONClient(db, lambda _: pytest.fail('No verification or subject call is required for a design request'))
    from edara.framework.execution.operations import ensure_schema as ensure_operations_schema
    from edara.framework.experiments.store import initialize as initialize_experiments

    ensure_operations_schema(db.conn)
    initialize_experiments(db.conn)
    experiments = ExperimentService(db.conn)
    rt = RuntimeService(db.conn)
    owner = rt.claim_owner('handoff-prep-owner', ttl_seconds=120)
    rt.start(successor['execution_id'], owner)
    try:
        with inherited_execution_context({
            'database': database_path(db.conn),
            'execution_id': successor['execution_id'],
            'owner_token': owner,
            'control_revision': successor['control_revision'],
        }):
            prep_job = start_job(db, kind='implement_experiment', phase='experiment', payload={'plan_version_id': plan['version_id']})
            result = experiments.implement(
                {
                    'job_id': prep_job,
                    'plan_version_id': plan['version_id'],
                    'mandate_version': science.mandate()['mandate_version'],
                    'idempotency_key': 'dispatch-prep-1',
                    'reason': 'Prepare the qualified Plan',
                },
                author,
                reference_client=unexpected,
                verifier=unexpected,
            )
    finally:
        rt.release(owner)
    assert result['status'] == 'needs_design'
    assert len(author.requests) == 1
    assert not db.fetchone('SELECT 1 FROM policy_science_requests')
    assert rt.get_execution(parent['execution_id'])['status'] == 'completed'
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
    db, science, parent, plan, cfg, cursor, _ = delivered_route(research)
    proposed = handoff.preview(db.conn, parent['execution_id'], cfg, budget_microusd=100_000)
    historical = {table: [dict(r) for r in db.fetchall('SELECT * FROM ' + table)] for table in
        ('research_versions', 'research_review_bundles', 'research_review_attempts', 'calls')}
    runtime = RuntimeService(db.conn)
    budget = runtime.budget()
    count = db.fetchone('SELECT count(*) n FROM execution_state')['n']
    _adopt(science.research, key='adopt-stage-duties-before-handoff', protocol=rubrics.PROTOCOL)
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


@pytest.mark.parametrize('has_completed_search', [False, True])
@pytest.mark.parametrize('execution_authorization', [False, True])
def test_search_receipt_walker_handles_alternating_human_and_program_edges(research, has_completed_search, execution_authorization):
    """Exercise plan_authorization_preview & authorize_experiments search-requirement binding across human and program edges."""
    from edara.framework.execution.store import digest, transaction
    from edara.framework.p1a.db import now

    with authorized(research, required=True) as (db, svc, contract, science, _, _):
        preferred = idea(svc, contract, 'preferred-search-walker')
        approve(db, svc, preferred)
        chosen = method(svc, contract, preferred, 'method-search-walker')
        approve(db, svc, chosen)
        proposal = make_version(
            svc,
            contract,
            'proposal',
            {
                'title': 'A prospective bounded comparison',
                'problem': 'The contrast has not been measured.',
                'gap': 'No controlled comparison exists.',
                'idea': 'Measure the declared contrast.',
                'method': ['Measure each independent unit.'],
                'validation': ['Report every declared observation.'],
                'rq_coverage': {'rq-1': 'direct'},
            },
            [chosen['version_id']],
        )
        approve(db, svc, proposal)
        origin = science.mandate()
        if has_completed_search:
            with transaction(db.conn):
                db.conn.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    ('scout-done-1', 'research', 'scout_query', 'scout', 'done', '{}', now()),
                )

    before = db.conn.total_changes
    preview_res = science.plan_authorization_preview(
        expected_mandate_version=origin['mandate_version'],
        expected_proposal_version=proposal['version_id'],
    )
    assert db.conn.total_changes == before
    if not has_completed_search:
        assert preview_res['applicable'] is False
        assert 'prior_search_requirement_incomplete' in preview_res['blocking_reasons']
        return

    assert preview_res['applicable'] is True, preview_res['blocking_reasons']
    assert preview_res['search_requirement_reuse'] == {
        'mandate_version': origin['mandate_version'],
        'topic_contract_version': origin['topic_contract_version'],
        'proposal_version_id': proposal['version_id'],
    }
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as auth:
        authorized_plan = science.authorize_experiments(
            scope='plan',
            expected_mandate_version=origin['mandate_version'],
            expected_proposal_version=proposal['version_id'],
            job_id=auth['execution_id'],
            idempotency_key='human-plan-proof',
            reason='Authorize Plan scope after verified scout query receipt',
        )
        assert authorized_plan['mandate']['authorization']['search_requirement_reuse'] == preview_res['search_requirement_reuse']
    if execution_authorization:
        with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as auth_exec:
            exec_res = science.authorize_experiments(
                scope='execution',
                expected_mandate_version=science.mandate()['mandate_version'],
                job_id=auth_exec['execution_id'],
                idempotency_key='exec-proof',
                reason='Authorize execution scope while retaining prior search provenance',
            )
            assert exec_res['mandate']['authorization']['search_requirement_reuse']['proposal_version_id'] == proposal['version_id']
