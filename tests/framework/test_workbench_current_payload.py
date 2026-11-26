"""The first UI response contains current facts; immutable histories load by reference."""
import copy
import json

from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments import store as exp_store
from edara.framework.experiments.responsibility import (
    POLICY as RESPONSIBILITY_POLICY,
    MandatePolicy,
    read_mandate,
    save_mandate,
)
from edara.framework.p1a.db import Database
from edara.framework.research.models import VersionRequest
from edara.framework.research.service import ResearchService
from edara.framework.ui.server import Workspace, create_app
from tests.framework.experiment_fixture import make_version as _make_exp_version, setup as _exp_setup
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import approve, research


def _setup_qualified_plan(research):
    db, svc, contract = research
    svc.apply_review_policy(
        svc.review_policy_preview(
            policy_version='research-stage/light-plan-v1',
            author_review_routing='author-review/v1',
        ),
        idempotency_key='qualified-routing-light',
        execution_context={'source': 'test', 'actor': 'fixture'},
    )
    experiments, base, proposal, old = _exp_setup(research)
    payload = copy.deepcopy(base['payload'])
    payload['protocol'] = [
        {'node_id': 'preflight', 'kind': 'compute', 'purpose': 'Check frozen inputs'},
        {
            'node_id': 'measure',
            'kind': 'model',
            'purpose': 'Measure independent input',
            'user': 'Return the observation',
            'dependencies': ['preflight'],
        },
    ]
    plan = _make_exp_version(svc, contract, 'experiment_plan', payload, [proposal['version_id']], artifact='model-plan')
    approve(db, svc, plan)
    narrow = MandatePolicy.model_validate({k: old[k] for k in MandatePolicy.model_fields if k in old}).model_dump(mode='json')
    narrow['allowed_actions'] = ['inspect', 'author_artifact', 'review_version', 'conclude', 'request_user_input']
    with exp_store.transaction(db.conn):
        original = save_mandate(db.conn, {**narrow, 'topic_contract_version': contract['version_id']}, old['mandate_version'])
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as execution:
        authorized = experiments.authorize({
            'job_id': execution['execution_id'],
            'scope': 'preparation',
            'expected_plan_version': plan['version_id'],
            'expected_mandate_version': original['mandate_version'],
            'idempotency_key': 'prepare-authority',
            'reason': 'Authorize preparation without subjects',
        })
    cfg = {
        'mode': 'fake',
        'authorization_scope': 'preparation',
        'preparation': {
            'schema_version': 'experiment-preparation/v1',
            'public_sources': True,
            'max_download_bytes': 2_000_000,
            'max_storage_bytes': 2_000_000,
            'max_item_bytes': 100_000,
            'timeout_seconds': 30,
            'responsibility_policy': RESPONSIBILITY_POLICY,
        },
        'experiment': {
            'endpoint': 'unix:///fixture.sock',
            'image_id': 'sha256:' + 'a' * 64,
            'environment_id': 'fixture-environment',
            'cost_per_hour_microusd': 0,
        },
        'experiment_model_profiles': {'subject': _profile().model_dump(mode='json')},
    }
    return db, svc, experiments, plan, authorized['mandate'], cfg


MARKER = 'RETAINED_HISTORICAL_BODY_NOT_FOR_INITIAL_PAGE'


def test_call_history_keeps_original_failed_request_response_and_fees(research):
    db, _, _ = research
    from edara.framework.ui.server import create_app, Workspace
    from fastapi.testclient import TestClient
    with db.transaction() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS calls ("
            "call_id TEXT PRIMARY KEY, job_id TEXT, kind TEXT, provider TEXT, model TEXT, "
            "request_sha256 TEXT, phase TEXT, attempt INTEGER, cost_microusd INTEGER DEFAULT 0, "
            "held_microusd INTEGER DEFAULT 0, request_json TEXT, response_sha256 TEXT, response_json TEXT, "
            "error TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute('INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,held_microusd,request_json,response_json,error,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('retained-failure','missing-legacy-job','fixture','fake','fixture','unknown',17,23,
             json.dumps({'original_request':MARKER}),json.dumps({'original_response':MARKER}),
             'Original network failure','saved-date','saved-date'))
    before = list(db.conn.iterdump())
    base = '/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        page = client.get(base+'/workbench-history?collection=calls&limit=1').json()
        assert page['items'][0]['status'] == 'unknown'
        detail = client.get(page['items'][0]['detail_url']).json()['stored_record']
        assert detail['cost_microusd'] == 17 and detail['held_microusd'] == 23
        assert detail['error'] == 'Original network failure'
        assert json.loads(detail['request_json']) == {'original_request':MARKER}
        assert json.loads(detail['response_json']) == {'original_response':MARKER}
    assert list(db.conn.iterdump()) == before


def current_fixture(research, *, unknown=False, history_count=24):
    db, service, experiments, plan, mandate, config = _setup_qualified_plan(research)
    family = plan['lineage_id']
    with db.transaction() as conn:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS policy_steps (step_id TEXT PRIMARY KEY, policy_run_id TEXT, step INTEGER, "
            "idempotency_key TEXT, observation_sha256 TEXT, action TEXT, decision_json TEXT, status TEXT, error TEXT, "
            "cost_microusd INTEGER DEFAULT 0, result_json TEXT, action_job_id TEXT, created_at TEXT);"
            "CREATE TABLE IF NOT EXISTS policy_science_admissions (admission_id TEXT PRIMARY KEY, job_id TEXT, step_id TEXT, "
            "family_id TEXT, branch_id TEXT, input_fingerprint TEXT, data_json TEXT, created_at TEXT);"
            "CREATE TABLE IF NOT EXISTS policy_science_outcomes (step_id TEXT PRIMARY KEY, admission_id TEXT, data_json TEXT, created_at TEXT);"
            "CREATE TABLE IF NOT EXISTS policy_science_conclusions (conclusion_id TEXT PRIMARY KEY, data_json TEXT, created_at TEXT);"
        )
    payload = MARKER + ' saved original content' * 8000
    records = []
    with db.transaction() as conn:
        for number in range(history_count):
            identity = f'history-{number:03}'
            admission = {'family_id':family, 'job_id':'job-'+identity, 'decision':{'action':'inspect'},
                'input_snapshot':{'versions':[], 'original_body':payload}, 'created_at':f'2026-01-01T00:00:{number:02}+00:00'}
            conn.execute('INSERT INTO policy_science_admissions VALUES(?,?,?,?,?,?,?,?)',
                ('admit-'+identity,'job-'+identity,identity,family,None,'fingerprint-'+identity,json.dumps(admission),admission['created_at']))
            outcome = {'step_id':identity,'admission_id':'admit-'+identity,'family_id':family,
                'research_progress':'none','material_changes':{},'result':{'status':'failed','original_body':payload},
                'candidate_activation':None,'created_at':admission['created_at']}
            conn.execute('INSERT INTO policy_science_outcomes VALUES(?,?,?,?)',
                         (identity,'admit-'+identity,json.dumps(outcome),admission['created_at']))
            conn.execute('INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,result,created_at) VALUES(?,?,?,?,?,?,?,?)',
                ('job-'+identity,'fixture','diagnostic','policy_actions','failed',json.dumps({'original_body':payload}),json.dumps(outcome['result']),admission['created_at']))
            conn.execute('INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,error,cost_microusd,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (identity,'history-run',number,identity,'snapshot','inspect',json.dumps({'original_body':payload}),
                 'failed','Original retained failure',17,json.dumps(outcome['result']),admission['created_at']))
            records.append(outcome)
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', config=config, budget_microusd=100000) as execution:
        if unknown:
            operation, _ = _prepare(db, 'uncertain-operation', 'uncertain-job')
            operation.claim('uncertain-operation')
            operation.record_failure('uncertain-operation', 1, FrameworkError('outcome_unknown','Original response still unknown'))
        runtime.control(execution['execution_id'], 'pause', expected_control_revision=0,
            idempotency_key='pause-fixture', reason='Keep fixture study paused')
    return db, service, plan, execution['execution_id'], records


def test_current_plan_keeps_upstream_delivery_in_history(research):
    db, service, plan, _, _ = current_fixture(research, history_count=0)
    proposal = service.get_version(plan['dependencies'][0]['version_id'])
    conclusion = {'conclusion_id':'old-proposal-delivery','status':'proposal_reviewed',
        'version_id':proposal['version_id'],'review_bundle_id':service.eligibility(proposal['version_id'])['review_bundle_id'],
        'reason':'Original upstream delivery retained','scope':'Original Proposal only'}
    with db.transaction() as conn:
        conn.execute('INSERT INTO policy_science_conclusions VALUES(?,?,?)',
                     (conclusion['conclusion_id'],json.dumps(conclusion),'original-date'))
    from fastapi.testclient import TestClient
    from edara.framework.ui.server import create_app, Workspace
    base='/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        current=client.get(base+'/workbench-state').json()
        assert current['policy']['current_task']['plan_version_id']==plan['version_id']
        assert not any(c['version_id']==proposal['version_id'] for c in current['policy']['conclusions'])
        original=client.get(base+'/workbench-history/conclusions/old-proposal-delivery').json()
        assert original['record']==conclusion


def test_first_response_is_small_and_does_not_build_full_histories(research, monkeypatch):
    from edara.framework.ui import workbench_api
    from edara.framework.experiments.service import ExperimentService
    db, _, plan, execution_id, _ = current_fixture(research)
    before = list(db.conn.iterdump())
    original_budget = RuntimeService(db.conn).budget()
    def forbidden(*args, **kwargs):
        raise AssertionError('First response eagerly constructed a full historical read model')
    monkeypatch.setattr(workbench_api, 'full_workbench_snapshot', forbidden)
    monkeypatch.setattr(ExperimentService, 'snapshot', forbidden)
    monkeypatch.setattr(RuntimeService, 'executions', forbidden)
    with TestClient(create_app([db.path.parent])) as client:
        response = client.get('/api/runs/'+Workspace(db.path.parent).run_id+'/workbench-state')
        assert response.status_code == 200, response.text
        value = response.json()
    assert value['schema_version'] == 'workbench/v2'
    assert len(response.content) < 300000 and MARKER not in response.text
    assert value['policy']['current_task']['plan_version_id'] == plan['version_id']
    current = next(e for e in value['runtime']['executions'] if e['execution_id']==execution_id)
    assert current['status'] == 'paused' and current['desired_control'] == 'pause'
    assert not set(current) & {'config','result','jobs'}
    assert value['budget'] == original_budget
    for version in [*value['research']['artifacts'], *value['research'].get('candidates',[])]:
        assert version['summary'] is True
        assert set(version['payload']) <= {'title','objective'}
        assert all(set(item) <= {'evidence_id'} for item in version.get('evidence',[]))
    assert list(db.conn.iterdump()) == before


def test_current_review_requirements_unknown_and_retires_view_full(research):
    db, _, _, execution_id, _ = current_fixture(research, unknown=True, history_count=3)
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    before = list(db.conn.iterdump())
    with TestClient(create_app([db.path.parent])) as client:
        full_resp = client.get(prefix+'/workbench-state?view=full')
        assert full_resp.status_code == 410
        current = client.get(prefix+'/workbench-state').json()
    assert current['schema_version'] == 'workbench/v2'
    assert current['budget']['unknown_hold_microusd'] > 0
    assert 'full_view_url' not in current['history']
    assert 'calls' not in [c['collection'] for c in current['history']['collections']]
    task = current['policy']['current_task']
    for key in ('plan_version_id','artifact_id','dependency_version_ids','qualification','requirements','current_findings','research_goals','output_pending','technical_pending'):
        assert key in task, key
    new_execution = next(e for e in current['runtime']['executions'] if e['execution_id']==execution_id)
    assert new_execution['desired_control'] == 'pause'
    assert new_execution['status'] == 'paused'
    assert list(db.conn.iterdump()) == before


def test_history_pages_and_details_retain_failures_and_original_content(research):
    db, _, _, _, records = current_fixture(research, history_count=24)
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    before = list(db.conn.iterdump())
    with TestClient(create_app([db.path.parent])) as client:
        first = client.get(prefix+'/workbench-history?collection=outcomes&cursor=0&limit=7')
        assert first.status_code == 200, first.text
        page = first.json()
        assert page['collection'] == 'outcomes' and page['total'] == 24
        found = []
        while True:
            found.extend(page['items'])
            assert all(MARKER not in json.dumps(item) for item in page['items'])
            if page['next_cursor'] is None: break
            page = client.get(prefix+'/workbench-history',params={'collection':'outcomes','cursor':page['next_cursor'],'limit':7}).json()
        assert len(found)==len({item['id'] for item in found})==24
        chosen = next(item for item in found if item['id']==records[0]['step_id'])
        raw = client.get(chosen['detail_url'])
        assert raw.status_code == 200 and MARKER in raw.text
        outcome = raw.json()['record']
        assert outcome['result'] == records[0]['result']
        decision = client.get(prefix+'/policy/decisions/'+records[0]['step_id']).json()
        assert decision['error']=='Original retained failure' and decision['cost_microusd']==17
        assert decision['result']==records[0]['result']
        assert client.get(prefix+'/workbench-state?view=full').status_code == 410
    assert list(db.conn.iterdump()) == before


def test_next_current_read_observes_real_gate_and_control_change(research):
    db, service, plan, execution_id, _ = current_fixture(research, history_count=0)
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        first = client.get(prefix+'/workbench-state').json()
        assert first['policy']['current_task']['qualification']['qualification']=='eligible'
        other = Database(db.path)
        try:
            runtime = RuntimeService(other.conn)
            changed = ResearchService(other.conn).create_version(VersionRequest(
                artifact_id=plan['artifact_id'],kind=plan['kind'],expected_head=plan['version_id'],
                topic_contract_version=plan['topic_contract_version'],dependency_version_ids=tuple(d['version_id'] for d in plan['dependencies']),
                idempotency_key='fixture-new-plan',reason='New scientific design requires a new Review',
                execution_context={'source':'test','actor':'fixture'},
                payload={**plan['payload'],'mandate_version':read_mandate(other.conn)['mandate_version'],
                         'objective':'A changed prospective design needs independent Review'}))
            runtime.control(execution_id,'resume',expected_control_revision=1,idempotency_key='fixture-resume')
        finally:
            other.close()
        second = client.get(prefix+'/workbench-state').json()
        assert second['policy']['current_task']['plan_version_id']==changed['version_id']
        assert second['policy']['current_task']['qualification']['qualification']=='undetermined'
        current = next(e for e in second['runtime']['executions'] if e['execution_id']==execution_id)
        assert current['desired_control']=='run' and current['control_revision']==2


def test_exact_non_head_dependency_retains_its_original_pending_review(research):
    db, service, plan, _, _ = current_fixture(research, history_count=0)
    proposal = service.get_version(plan['dependencies'][0]['version_id'])
    method = service.get_version(proposal['dependencies'][0]['version_id'])
    reviewers = [{'reviewer_id':'new-pending-slot','model_family':'new-pending-family','config_hash':'a'*64}]
    bundle = service.prepare_review({'version_id':method['version_id'],'expected_head':method['version_id'],
        'expected_topic_contract_version':method['topic_contract_version'],'idempotency_key':'pending-dependency-review',
        'mode':'fake','execution_context':{'source':'test','actor':'fixture'}},
        service.review_policy(method['version_id'],reviewers=reviewers))
    service.create_version(VersionRequest(artifact_id=method['artifact_id'],kind='method',expected_head=method['version_id'],
        topic_contract_version=method['topic_contract_version'],dependency_version_ids=tuple(d['version_id'] for d in method['dependencies']),
        idempotency_key='method-head-changed',reason='Record an alternative exact method version',
        execution_context={'source':'test','actor':'fixture'},payload={**method['payload'],'steps':[*method['payload']['steps'],'Recheck the prospective contrast']}))
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        assert client.get(prefix+'/workbench-state?view=full').status_code == 410
        current = client.get(prefix+'/workbench-state').json()
    pending = current['policy']['current_task']['technical_pending']
    assert any(item.get('bundle_id')==bundle['bundle_id'] for item in pending)


def test_unrelated_newer_execution_does_not_take_ownership_of_current_plan(research):
    db, _, _, current_execution, _ = current_fixture(research, history_count=0)
    runtime = RuntimeService(db.conn)
    unrelated = runtime.submit({'kind':'diagnostic','scope':'unrelated saved operation'},
        idempotency_key='unrelated-newer-execution',budget_microusd=0,config={'mode':'fake'})
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        current = client.get(prefix+'/workbench-state').json()
    # A known current execution or honest ambiguity is safe; row order alone
    # cannot make the unrelated diagnostic the owner of the scientific Plan.
    assert current['policy']['current_task']['execution_id'] in {None,current_execution}
    assert current['policy']['current_task']['execution_id'] != unrelated['execution_id']
    assert current['runtime']['other_unfinished_count'] >= 1


def test_closed_output_failure_is_not_reloaded_but_raw_detail_stays_available(research):
    from tests.framework.test_execution_operations import _raw
    db, _, _, _, _ = current_fixture(research, history_count=0)
    with execution_scope(db, kind='closed-history-fixture', config={'mode':'fake'}, budget_microusd=100000):
        operations, prepared = _prepare(db, 'closed-failure', 'closed-consumer')
        operations.claim('closed-failure')
        operations.capture_raw('closed-failure', 1, _raw(prepared, content=json.dumps({'error':MARKER})))
    raw_id = db.fetchone("SELECT raw_id FROM execution_raw_responses WHERE operation_id='closed-failure'")['raw_id']
    from edara.framework.execution.store import canonical, digest
    with db.transaction() as conn:
        conn.execute("UPDATE jobs SET status='done' WHERE job_id='closed-consumer'")
        proc_rec = {
            'processing_id': 'retained-failure', 'operation_id': 'closed-failure', 'raw_id': raw_id,
            'processor_version': 'structured-output-processing/fixture', 'status': 'invalid',
            'result': None, 'result_json': None, 'error_code': 'model_json_shape',
            'error': json.dumps({'original_failure': MARKER}), 'created_at': 'fixture',
        }
        conn.execute(
            'INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)',
            (f'processing:closed-failure:{raw_id}:structured-output-processing/fixture',
             digest(['closed-failure', raw_id, 'structured-output-processing/fixture']),
             'operation_processing', None, canonical(proc_rec), 'fixture'),
        )
        conn.execute('INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,action,decision_json,status,result_json,action_job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('closed-step','history',1,'closed-step','bound','inspect','{}','done',json.dumps({'status':'failed','original':MARKER}),
             'closed-consumer','fixture'))
    before = list(db.conn.iterdump())
    prefix = '/api/runs/'+Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent])) as client:
        current = client.get(prefix+'/workbench-state')
        assert current.status_code==200, current.text
        assert current.json()['policy']['current_task']['output_pending'] == []
        assert MARKER not in current.text
        detail = client.get(prefix+'/operations/closed-failure')
        assert detail.status_code==200, detail.text
        operation = detail.json().get('operation', detail.json())
        assert operation['operation_id']=='closed-failure'
        assert operation['raw']['raw_id']==raw_id
        retained = client.get(prefix+'/policy/decisions/closed-step').json()
        assert retained['result']['original']==MARKER and retained['status']=='done'
    assert list(db.conn.iterdump())==before


def test_legacy_empty_current_and_history_reads_do_not_initialize_database(tmp_path):
    db = Database(tmp_path/'research.db')
    before = list(db.conn.iterdump())
    try:
        prefix = '/api/runs/'+Workspace(tmp_path).run_id
        with TestClient(create_app([tmp_path])) as client:
            current = client.get(prefix+'/workbench-state')
            assert current.status_code == 200 and current.json()['research']['legacy_unbound']
            for collection in ('families','admissions','outcomes','strategy_windows','conclusions','executions','versions','decisions'):
                response=client.get(prefix+'/workbench-history',params={'collection':collection,'cursor':'0','limit':20})
                assert response.status_code==200, response.text
                assert response.json()['items']==[]
        assert list(db.conn.iterdump())==before
    finally:
        db.close()


def test_unified_research_tree_projection_matches_across_workbench_state_tree_endpoint_and_ro_adapter(research):
    from edara.framework.policy import tree_store
    from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter

    db, svc, plan, execution_id, _ = current_fixture(research, history_count=0)
    proposal = svc.get_version(plan['dependencies'][0]['version_id'])
    tree_store.ensure_tree_schema(db.conn)
    root_br = tree_store.insert_branch(
        db.conn,
        branch_id='br-root',
        execution_id=execution_id,
        artifact_id=proposal['artifact_id'],
        kind='proposal',
        fork_reason='initial',
        origin_version_id=proposal['version_id'],
    )
    cp_root = tree_store.insert_checkpoint(
        db.conn,
        checkpoint_id='cp-root',
        execution_id=execution_id,
        branch_id=root_br['branch_id'],
        stage='stage_5',
        stage_status='invalidated',
        version_id=proposal['version_id'],
        stage_dependency_digest='dig-root',
        score_metrics={'review_score': 4.2, 'elo_score': 1510.0},
    )
    trg_confirmed = tree_store.insert_reopen_trigger(
        db.conn,
        trigger_id='trg-tier-b-confirmed',
        execution_id=execution_id,
        source_version_id=plan['version_id'],
        target_version_id=proposal['version_id'],
        target_kind='proposal',
        trigger_kind='user_change',
        trigger_ref='ref-confirmed',
        source_sha256='sha-confirmed',
        affected_fields=['method'],
        failure_attribution='method_design',
        empirically_validated=False,
    )
    tree_store.confirm_reopen_trigger(
        db.conn,
        trigger_id=trg_confirmed['trigger_id'],
        actor='human',
        reason='Confirmed Tier B trigger',
        idempotency_key='confirm-tier-b-1',
    )
    trg_unconfirmed = tree_store.insert_reopen_trigger(
        db.conn,
        trigger_id='trg-tier-b-pending',
        execution_id=execution_id,
        source_version_id=plan['version_id'],
        target_version_id=proposal['version_id'],
        target_kind='proposal',
        trigger_kind='user_change',
        trigger_ref='ref-pending',
        source_sha256='sha-pending',
        affected_fields=['validation'],
        failure_attribution='method_design',
        empirically_validated=False,
    )
    child_br = tree_store.insert_branch(
        db.conn,
        branch_id='br-child',
        execution_id=execution_id,
        parent_branch_id=root_br['branch_id'],
        origin_checkpoint_id=cp_root['checkpoint_id'],
        origin_version_id=plan['version_id'],
        artifact_id=plan['artifact_id'],
        kind='experiment_plan',
        fork_reason='user_change',
    )
    tree_store.insert_checkpoint(
        db.conn,
        checkpoint_id='cp-child',
        execution_id=execution_id,
        branch_id=child_br['branch_id'],
        parent_checkpoint_id=cp_root['checkpoint_id'],
        stage='stage_5b',
        stage_status='completed',
        version_id=plan['version_id'],
        stage_dependency_digest='dig-child',
        reopen_trigger_id=trg_confirmed['trigger_id'],
        score_metrics={'review_score': 4.8, 'novelty_verified': True},
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE execution_state SET active_branch_id=?, active_checkpoint_id=?, execution_profile='tree_research' WHERE execution_id=?",
            (child_br['branch_id'], 'cp-child', execution_id),
        )

    before = list(db.conn.iterdump())
    ro_proj = LegacyReadOnlyAdapter(db.conn).research_tree_projection()
    prefix = '/api/runs/' + Workspace(db.path.parent).run_id
    with TestClient(create_app([db.path.parent], read_only=True)) as client:
        wb_tree = client.get(prefix + '/workbench-state').json()['policy']['research_tree']
        ep_tree = client.get(prefix + '/research-tree').json()

    assert wb_tree == ep_tree == json.loads(json.dumps(ro_proj))
    assert ep_tree['enabled'] is True
    assert ep_tree['protocol'] == 'tree-pipeline/v2'
    assert ep_tree['execution_profile'] == 'tree_research'
    assert ep_tree['execution_id'] == execution_id
    assert ep_tree['status'] == 'completed'
    assert ep_tree['active_branch_id'] == 'br-child'
    assert ep_tree['active_path'] == ['br-root', 'br-child']
    assert ep_tree['active_version_ids'] == [proposal['version_id'], plan['version_id']]
    assert ep_tree['final_version_id'] == plan['version_id']
    by_id = {b['branch_id']: b for b in ep_tree['branches']}
    assert by_id['br-root']['status'] == 'invalidated'
    assert by_id['br-root']['parent_id'] is None
    assert by_id['br-root']['reason'] == 'initial'
    assert by_id['br-root']['version_ids'] == [proposal['version_id']]
    assert by_id['br-child']['status'] == 'completed'
    assert by_id['br-child']['parent_id'] == 'br-root'
    assert by_id['br-child']['reason'] == 'user_change'
    assert by_id['br-child']['version_id'] == plan['version_id']
    assert by_id['br-child']['priority'] == 2
    assert len(ep_tree['checkpoints']) == 2
    trg_map = {t['trigger_id']: t for t in ep_tree['reopen_triggers']}
    assert trg_map[trg_confirmed['trigger_id']]['confirmed'] is True
    assert trg_map[trg_unconfirmed['trigger_id']]['confirmed'] is False
    assert list(db.conn.iterdump()) == before
