"""One Topic ledger, explicit source carryover, isolated scientific research rounds."""
from copy import deepcopy
import json
import sqlite3
import uuid

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.policy import research_rounds as rounds, research_tree
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.models import ExecutionContext
from tests.framework.test_research_versions import idea_request, approve, promotion

CAP = 1_000_000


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


def captured_rejection(db, *, budget=CAP):
    import base64
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.providers.live import prepare_call
    from edara.framework.research.service import ResearchService
    from edara.framework.storage.legacy_ro_adapter import describe
    from tests.framework.test_p1a_live_ledger import _profile
    profile = _profile()
    plan_cfg = {'mode': 'fake', 'authorization_scope': 'research_plan',
                'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'}}
    configuration = {**plan_cfg, 'profile': profile.model_dump(mode='json')}
    operation_id = 'retained-test-' + uuid.uuid4().hex
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=configuration, budget_microusd=budget) as execution:
        science = PolicyScienceService(db.conn); science.initialize()
        science.ensure_mandate(ResearchService(db.conn).current_contract()['version_id'])
        science.configure_research_tree(configuration, execution['execution_id'])
        job = start_job(db, kind='policy', phase='policy', payload={'fixture': 'original rejected request'})
        prepared = prepare_call(profile, [SystemMessage(content='A fixed rejected policy request'), HumanMessage(content='Original oversized fixture input')], [], output_limit=4096)
        request = {'system': 'A fixed rejected policy request', 'user': 'Original oversized fixture input', 'prepared': prepared.model_dump(mode='json')}
        operations = OperationService(db.conn); operations.initialize()
        operations.prepare(operation_id, job_id=job, kind='policy_selection', profile=profile, prepared=prepared, request=request)
        operations.claim(operation_id)
        error = {'error': {'type': 'invalid_request_error', 'code': 'invalid_request_error',
            'message': "This model's maximum context length is 100 tokens. However, you requested 200 tokens. Please reduce the length of the messages or completion."}}
        raw = RawModelResponse(status_code=400, headers={}, request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(error).encode()).decode())
        operations.capture_raw(operation_id, 1, raw)
        with pytest.raises(FrameworkError):
            operations.process_saved(operation_id)
        db.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (job,)); db.conn.commit()
        runtime.finish(execution['execution_id'], 'failed', error='Captured context rejection; billing remains unconfirmed')
    value = describe(db.conn, operation_id)
    assert OperationService(db.conn).get(operation_id)['processing']['error_code'] == 'model_context_exceeded'
    return {'execution_id': execution['execution_id'], 'operation_id': operation_id, 'held_microusd': value['held_microusd'],
            'descriptor': value, 'rows': liability_rows(db.conn, operation_id)}


def authorized_config(db, predecessor, operation_id, cap=CAP, **extra):
    from edara.framework.storage.legacy_ro_adapter import describe
    plan_cfg = {'mode': 'fake', 'authorization_scope': 'research_plan',
                'research_tree': {'protocol': 'priority-dfs/v1', 'completion_target': 'plan_reviewed'}}
    return {**plan_cfg, 'engineering_predecessor_execution_id': predecessor,
            'retained_billing_liabilities': {'protocol': 'retained-rejected-billing/v1',
                'authorization_id': 'explicit-fixture-user-authorization', 'authorization_sha256': 'a' * 64,
                'topic_budget_limit_microusd': cap, 'operations': [describe(db.conn, operation_id)]}, **extra}


def pending_zero_cost_operation(db, *, kind, round_id=None):
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.providers.live import prepare_call
    from tests.framework.test_p1a_live_ledger import _profile
    profile = _profile().model_copy(update={'pricing': _profile().pricing.model_copy(update={
        'input_microusd_per_million': 0, 'output_microusd_per_million': 0, 'cached_input_microusd_per_million': 0})})
    identity = 'future-' + uuid.uuid4().hex
    with execution_scope(db, kind='pending-fixture', config={'mode': 'fake', 'profile': profile.model_dump(mode='json'),
            **({'round_id': round_id} if round_id else {})}, budget_microusd=CAP) as execution:
        job = start_job(db, kind='model', phase='fixture', payload={'identity': identity})
        prepared = prepare_call(profile, [SystemMessage(content='Future independent request'), HumanMessage(content=identity)], [], output_limit=100)
        request = {'system': 'Future independent request', 'user': identity, 'prepared': prepared.model_dump(mode='json')}
        ops = OperationService(db.conn); ops.prepare(identity, job_id=job, kind='fixture', profile=profile, prepared=prepared, request=request); ops.claim(identity)
        ops.record_failure(identity, 1, FrameworkError('response_lost', 'Unknown delivery'))
        RuntimeService(db.conn).finish(execution['execution_id'], 'failed', error='Retained future uncertainty fixture')
    return identity


@pytest.fixture
def research(tmp_path):
    from pathlib import Path
    from edara.framework.policy.bootstrap import bootstrap
    from edara.framework.p1a.db import Database, now
    from edara.framework.research.service import ResearchService
    from tests.framework.test_policy_bootstrap import factories
    manifest=bootstrap(tmp_path/'bootstrapped','A bounded research-round fixture',mode='fake',
        budget_microusd=CAP,evidence_search_policy=None,**factories([]))
    db=Database(Path(manifest['workspace'])/'research.db')
    service=ResearchService(db.conn);contract=service.current_contract();stamp=now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)",('p','Paper','fixture','raw-hash','fixture','fake','parsed',stamp))
        conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ('s','p',1,'Result','Observed a bounded effect.','section-hash',stamp))
        for identity in ('e1','e2'):
            conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identity,'p','s','atom','A bounded effect was observed.','{}','Observed a bounded effect.','admitted','accepted_with_limits',stamp))
        conn.execute("INSERT INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ('g','missing_bridge','The bridge has not been evaluated.','["e1","e2"]','[]','[]','A comparison is missing.','["rq-1"]',stamp))
    yield db,service,contract
    db.close()


def initialize(db, service, contract):
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    if not runtime.budget()['initialized']:
        runtime.open_budget(CAP, idempotency_key='round-fixture-budget')
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract['version_id'], evidence_search_policy=None)
    return runtime, science


def make_round_request(db, service, contract, *, predecessor=None, authorization=None, paper_ids=('p',)):
    runtime, science = initialize(db, service, contract)
    previous = runtime.get_execution(predecessor) if predecessor else None
    return {'expected_round_id': rounds.active_id(db.conn),
        'expected_topic_contract_version': contract['version_id'], 'expected_mandate_version': science.mandate()['mandate_version'],
        'predecessor_execution_id': predecessor, 'expected_control_revision': previous['control_revision'] if previous else None,
        'evidence_search_policy': rounds.POLICY, 'material_carryover':{'paper_ids':list(paper_ids),'document_sha256s':[]},
        'retained_billing_liabilities':authorization, 'reason':'Rebuild the source-first research scope without inheriting scientific outputs.'}


def start_round(db, proposed, *, key='round-start'):
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='research_round_start', source='cli', actor='fixture-user',
            config={'mode':'local'}, budget_microusd=0, idempotency_key=key) as execution:
        result = rounds.start(db.conn, proposed, idempotency_key=key,
            execution_context={'source':'cli','actor':'fixture-user','execution_id':execution['execution_id']})
        runtime.finish(execution['execution_id'], result=result)
    return result


def policy_config(receipt):
    return {'mode':'fake','round_id':receipt['round_id'],'evidence_search_policy':rounds.POLICY,
        'authorization_scope':'research_plan','research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'},
        'retained_billing_liabilities':receipt.get('retained_billing_liabilities')}


@pytest.mark.parametrize('goal', ['plan_reviewed','plan_delivered'])
def test_new_round_accepts_explicit_complete_plan_goal_without_experiment_authority(research, goal):
    db, service, contract = research
    request = {**make_round_request(db, service, contract), 'completion_target':goal}
    proposed = rounds.preview(db.conn, request)
    receipt = start_round(db, proposed)
    assert receipt['request']['completion_target'] == goal
    assert research_tree.configuration(db.conn)['completion_target'] == goal
    config = policy_config(receipt)
    config['research_tree']['completion_target'] = receipt['request']['completion_target']
    runtime = RuntimeService(db.conn)
    execution = runtime.submit({'kind':'policy','policy_run_id':'complete-plan-goal'},
        idempotency_key='complete-plan-goal', budget_microusd=CAP, config=config)
    assert execution['config']['research_tree']['completion_target'] == goal
    assert execution['config']['authorization_scope'] == 'research_plan'
    assert not execution['config'].get('experiment')


@pytest.mark.parametrize('goal', [None, {}, [], 'preparation_ready', 'inconclusive'])
def test_new_round_rejects_invalid_goal_without_mutating_preview_inputs(research, goal):
    db, service, contract = research
    before = list(db.conn.iterdump())
    with pytest.raises(FrameworkError) as invalid:
        rounds.preview(db.conn, {**make_round_request(db, service, contract), 'completion_target':goal})
    assert invalid.value.code == 'research_round_goal_invalid'
    assert list(db.conn.iterdump()) == before


def test_goal_preview_tampering_and_existing_round_retarget_are_rejected(research):
    db, service, contract = research
    preview = rounds.preview(db.conn, make_round_request(db, service, contract))
    assert preview['request']['completion_target'] == 'plan_reviewed'
    changed = deepcopy(preview)
    changed['request']['completion_target'] = 'plan_delivered'
    with pytest.raises(FrameworkError, match='preview hash'):
        start_round(db, changed, key='tampered')
    receipt = start_round(db, preview)
    budget = RuntimeService(db.conn).budget()
    config = policy_config(receipt)
    config['research_tree']['completion_target'] = 'plan_delivered'
    with execution_scope(db, kind='policy', config=config, budget_microusd=CAP) as execution:
        with pytest.raises(FrameworkError) as denied:
            PolicyScienceService(db.conn).configure_research_tree(config, execution['execution_id'])
        assert denied.value.code == 'research_tree_authorization_conflict'
    assert research_tree.configuration(db.conn)['completion_target'] == 'plan_reviewed'
    assert rounds.active(db.conn) == receipt
    assert RuntimeService(db.conn).budget() == budget


def test_fresh_round_preview_is_readonly_and_start_has_no_scientific_or_budget_effect(research):
    db, service, contract = research
    request = make_round_request(db, service, contract)
    before_budget = RuntimeService(db.conn).budget()
    before_calls = db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    before = deepcopy(request)
    with sqlite3.connect(db.path.as_uri()+'?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        proposed = rounds.preview(conn, request)
        assert conn.total_changes == 0
    assert proposed['applicable'] and request == before
    assert proposed['materials']['papers'][0]['paper_id'] == 'p'
    assert proposed['science_inheritance'] == 'sources_only'
    receipt = start_round(db, proposed)
    assert rounds.active_id(db.conn) == receipt['round_id']
    assert RuntimeService(db.conn).budget() == before_budget
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == before_calls
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n'] == 0
    assert research_tree.current_cursor(db.conn)['status'] == 'selecting'
    assert rounds.start(db.conn, proposed, idempotency_key='round-start', execution_context={}) == receipt
    assert db.fetchone('SELECT COUNT(*) n FROM policy_research_rounds')['n'] == 1


def test_round_keeps_waiting_predecessor_and_exact_original_liability(research):
    db, service, contract = research
    original = captured_rejection(db, budget=CAP)
    authorization = authorized_config(db, original['execution_id'], original['operation_id'])
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config=authorization, budget_microusd=CAP) as predecessor:
        runtime.finish(predecessor['execution_id'], 'waiting', result={'status':'needs_user_decision'})
    before_rows = liability_rows(db.conn, original['operation_id'])
    before_previous = dict(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?',(predecessor['execution_id'],)))
    before_budget = runtime.budget()
    proposed = rounds.preview(db.conn, make_round_request(db, service, contract,
        predecessor=predecessor['execution_id'], authorization=authorization['retained_billing_liabilities']))
    assert proposed['applicable'], proposed
    receipt = start_round(db, proposed)
    assert runtime.get_execution(predecessor['execution_id'])['status'] == 'waiting'
    assert dict(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?',(predecessor['execution_id'],))) == before_previous
    assert liability_rows(db.conn, original['operation_id']) == before_rows
    assert runtime.budget() == before_budget
    created = runtime.submit({'kind':'policy'},idempotency_key='new-round-policy',source='cli',actor='fixture-user',
        budget_microusd=CAP,config=policy_config(receipt))
    assert created['config']['round_id'] == receipt['round_id']
    assert 'engineering_predecessor_execution_id' not in created['config']
    assert runtime.budget()['unknown_hold_microusd'] == original['held_microusd']
    assert liability_rows(db.conn, original['operation_id']) == before_rows
    with pytest.raises(FrameworkError,match='Historical executions'):
        runtime.control(predecessor['execution_id'],'resume',expected_control_revision=predecessor['control_revision'],idempotency_key='old-resume')
    assert dict(db.fetchone('SELECT * FROM execution_state WHERE execution_id=?',(predecessor['execution_id'],))) == before_previous


def test_round_preview_does_not_cover_another_zero_cost_unknown(research):
    db, service, contract = research
    original = captured_rejection(db,budget=CAP)
    authorization = authorized_config(db,original['execution_id'],original['operation_id'])['retained_billing_liabilities']
    other = pending_zero_cost_operation(db,kind='transport')
    request = make_round_request(db,service,contract,predecessor=original['execution_id'],authorization=authorization)
    result = rounds.preview(db.conn,request)
    assert not result['applicable']
    assert 'unresolved_operation' in result['blocking_reasons'] or 'unresolved_call' in result['blocking_reasons']
    assert liability_rows(db.conn,original['operation_id']) == original['rows']


@pytest.mark.parametrize('defect',['stale_budget','wrong_material','stale_preview'])
def test_round_start_rejects_changed_input_without_new_round(research,defect):
    db, service, contract = research
    request=make_round_request(db,service,contract)
    if defect == 'wrong_material':
        request['material_carryover']['paper_ids']=['not-a-paper']
        with pytest.raises(FrameworkError):rounds.preview(db.conn,request)
        return
    proposed=rounds.preview(db.conn,request)
    if defect == 'stale_budget':
        RuntimeService(db.conn).grant('topic',1,idempotency_key='fixture-budget-change')
    else:
        proposed['materials']['papers'][0]['raw_sha256']='changed'
    with pytest.raises(FrameworkError):start_round(db,proposed)
    assert rounds.active_id(db.conn) is None


def test_new_round_isolates_old_versions_focus_selection_and_tree_without_rewriting_them(research):
    db, service, contract = research
    initialize(db,service,contract)
    old = service.create_version(idea_request(contract))
    old_qualification = approve(db,service,old)
    service.promote(promotion(service,old))
    science=PolicyScienceService(db.conn)
    science.focus(old['version_id'],expected_focus_revision=0,idempotency_key='old-focus',reason='The prior scientific focus.')
    runtime=RuntimeService(db.conn)
    with execution_scope(db,kind='policy',source='cli',actor='fixture-user',config={'mode':'fake'},budget_microusd=CAP) as predecessor:
        runtime.finish(predecessor['execution_id'],result={'status':'done'})
    research_tree.configure(db.conn, {'authorization_scope':'research_plan',
        'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_reviewed'}})
    research_tree.sync(db.conn)
    research_tree.activate(db.conn,old['version_id'],reason='Retain the earlier scientific route.',idempotency_key='old-route')
    old_tree = deepcopy(research_tree.view(db.conn))
    protected={t:[dict(x) for x in db.conn.execute('SELECT * FROM '+t+' ORDER BY rowid')] for t in
        ['research_versions','research_heads','research_selection','research_review_bundles','research_review_attempts','policy_science_focus',
         'policy_research_tree_config','policy_research_tree_cursor','policy_research_branches','policy_research_tree_versions','policy_research_tree_events']}
    proposed=rounds.preview(db.conn,make_round_request(db,service,contract,predecessor=predecessor['execution_id']))
    assert proposed['applicable'],proposed
    receipt=start_round(db,proposed)
    assert service.snapshot()['artifacts'] == []
    assert research_tree.view(db.conn)['branches'] == []
    assert research_tree.view(db.conn)['status'] == 'selecting'
    assert service.current_selection() is None
    assert science.focus()['version_id'] is None
    assert service.eligibility(old['version_id']) == old_qualification
    with rounds.historical_scope(db.conn,None):
        assert rounds.active_id(db.conn) == receipt['round_id'] and rounds.scope_id(db.conn) is None
        assert service.snapshot()['candidates'][0]['version_id'] == old['version_id']
        assert service.current_selection()['version_id'] == old['version_id']
        assert science.focus()['version_id'] == old['version_id']
        assert research_tree.view(db.conn) == old_tree
        assert research_tree.branch_for(db.conn,old['version_id']) == old_tree['active_branch_id']
        with pytest.raises(FrameworkError):research_tree.configure(db.conn,policy_config(receipt))
    for table,before in protected.items():
        assert [dict(x) for x in db.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')] == before
    with pytest.raises(FrameworkError,match='Historical heads|historical heads'):
        service.create_version(idea_request(contract,head=old['version_id'],key='revise-old'))
    with pytest.raises(FrameworkError,match='another research round'):
        service._context(ExecutionContext(source='human',actor='user'))
    with pytest.raises(FrameworkError):
        runtime.submit({'kind':'policy'},idempotency_key='missing-round',source='cli',actor='user',budget_microusd=CAP,
            config={k:v for k,v in policy_config(receipt).items() if k != 'round_id'})
    assert ExecutionContext(source='human',actor='user').model_dump(mode='json').get('round_id') is None


def test_carried_document_bytes_are_rechecked_before_round_adoption(research):
    import hashlib
    db, service, contract = research
    source=db.path.parent/'seed.pdf';source.write_bytes(b'%PDF-1.4 fixture seed bytes')
    identity=hashlib.sha256(source.read_bytes()).hexdigest()
    (db.path.parent/'topic.json').write_text(json.dumps({'documents':[{'path':str(source),'sha256':identity,'title':'Seed'}]}))
    request=make_round_request(db,service,contract,paper_ids=())
    request['material_carryover']['document_sha256s']=[identity]
    proposed=rounds.preview(db.conn,request)
    assert proposed['applicable']
    source.write_bytes(b'%PDF-1.4 changed after preview')
    with pytest.raises(FrameworkError,match='differs from its authorized hash'):
        start_round(db,proposed)
    assert rounds.active_id(db.conn) is None


def test_round_projection_and_pagination_exclude_old_science_but_keep_explicit_sources(research):
    from edara.framework.policy.delivery import snapshot as delivery_snapshot
    db, service, contract = research
    _, science = initialize(db, service, contract)
    marker = 'OLD_SCIENTIFIC_DRAFT_MUST_NOT_ENTER_NEW_ROUND'
    request = idea_request(contract)
    service.create_version(request.model_copy(update={'payload': {**request.payload, 'prediction': marker}}))
    with execution_scope(db, kind='policy', source='cli', actor='fixture-user', config={'mode': 'fake'}, budget_microusd=CAP) as predecessor:
        science.request_user_input({'status': 'needs_user_decision', 'question': marker,
            'reason': 'Old round user prompt.', 'expected_mandate_version': science.mandate()['mandate_version'],
            'idempotency_key': 'old-round-question'})
        RuntimeService(db.conn).finish(predecessor['execution_id'], 'waiting', result={'status': 'needs_user_decision'})
    proposed = rounds.preview(db.conn, make_round_request(db, service, contract, predecessor=predecessor['execution_id']))
    assert proposed['applicable'], proposed
    receipt = start_round(db, proposed)
    view = service.snapshot()
    assert receipt['round_id'] == rounds.active_id(db.conn)
    assert view['artifacts'] == []
    assert marker not in json.dumps(view)
    assert rounds.allows_paper(db.conn, 'p') and rounds.allows_evidence(db.conn, 'e1') and rounds.allows_evidence(db.conn, 'e2')
    assert rounds.filter_collection(db.conn, 'executions', RuntimeService(db.conn).executions()) == []
    assert delivery_snapshot(db.conn)['policy_run'] is None
    with rounds.historical_scope(db.conn, None):
        assert rounds.filter_collection(db.conn, 'executions', RuntimeService(db.conn).executions())
        assert marker in json.dumps(service.snapshot())


def test_policy_and_human_commands_cannot_steal_a_round_binding(research):
    db,service,contract=research
    receipt=start_round(db,rounds.preview(db.conn,make_round_request(db,service,contract)))
    runtime=RuntimeService(db.conn)
    for config in ({'mode':'local'},{'mode':'local','round_id':'round-foreign'}):
        with pytest.raises(FrameworkError,match='explicit round binding'):
            runtime.submit({'kind':'research_version'},idempotency_key='bad-local-'+digest(config),source='human',actor='user',config=config)
    with pytest.raises(FrameworkError,match='draft round binding'):
        runtime.submit({'kind':'research_review'},idempotency_key='bad-review',source='human',actor='user',config={'mode':'fake'})
    with pytest.raises(FrameworkError,match='actual owned execution'):
        service._context(ExecutionContext(source='system',actor='forged',round_id=receipt['round_id']))
    assert service._context(ExecutionContext(source='human',actor='user',round_id=receipt['round_id'])).round_id == receipt['round_id']


def test_round_cli_preview_and_start_use_local_zero_send_path(research,capsys):
    from edara.framework.policy.cli import main
    db,service,contract=research
    request=make_round_request(db,service,contract)
    request_path=db.path.parent/'round-request.json';request_path.write_text(json.dumps(request))
    calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    budget=RuntimeService(db.conn).budget()
    assert main(['research-round-preview','--workspace',str(db.path.parent),'--request-file',str(request_path)]) == 0
    proposed=json.loads(capsys.readouterr().out)
    assert proposed['applicable'] and rounds.active_id(db.conn) is None
    preview_path=db.path.parent/'round-preview.json';preview_path.write_text(json.dumps(proposed))
    args=['research-round-start','--workspace',str(db.path.parent),'--preview-file',str(preview_path),'--idempotency-key','cli-round-start']
    assert main(args) == 0
    first=json.loads(capsys.readouterr().out)
    assert main(args) == 0
    repeated=json.loads(capsys.readouterr().out)
    assert first == repeated
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls
    assert RuntimeService(db.conn).budget() == budget
    assert RuntimeService(db.conn).get_execution(first['start_execution_id'])['config']['mode'] == 'local'


def test_historical_read_context_cannot_publish_even_with_current_round_field(research):
    db,service,contract=research
    receipt=start_round(db,rounds.preview(db.conn,make_round_request(db,service,contract)))
    before=db.conn.total_changes
    with rounds.historical_scope(db.conn,None):
        with pytest.raises(FrameworkError,match='Historical R1 projections'):
            service.create_version(idea_request(contract).model_copy(update={'execution_context':ExecutionContext(source='human',actor='user',round_id=receipt['round_id'])}))
        with pytest.raises(FrameworkError,match='Historical scientific projections'):
            PolicyScienceService(db.conn).focus(None,expected_focus_revision=0,idempotency_key='wrong-scope',reason='Must remain a read.')
    assert db.conn.total_changes == before


def test_manual_contract_without_bootstrap_cannot_start_first_round(tmp_path):
    from edara.framework.p1a.db import Database
    from edara.framework.research.service import ResearchService
    db=Database(tmp_path/'manual-topic.db')
    try:
        service=ResearchService(db.conn);service.initialize()
        contract=service.register_contract({'topic':'A manually saved topic','rq_ids':['rq-1'],
            'research_questions':['What changes the outcome?'],'scope_rq_ids':['rq-1'],
            'required_rq_ids_by_stage':{stage:['rq-1'] for stage in ['idea','method','proposal']}})
        proposed=rounds.preview(db.conn,make_round_request(db,service,contract,paper_ids=()))
        assert not proposed['applicable'] and 'bootstrap_required' in proposed['blocking_reasons']
        assert proposed['bootstrap_receipt'] is None
        with pytest.raises(FrameworkError):start_round(db,proposed)
        assert rounds.active_id(db.conn) is None
    finally:db.close()


def test_nested_read_cache_distinguishes_current_and_legacy_round(research):
    from edara.framework.execution.read_scope import read_scope
    db,service,contract=research
    initialize(db,service,contract)
    old=service.create_version(idea_request(contract))
    old_qualification=approve(db,service,old)
    runtime=RuntimeService(db.conn)
    with execution_scope(db,kind='policy',config={'mode':'fake'},budget_microusd=CAP) as previous:
        runtime.finish(previous['execution_id'],result={'status':'done'})
    receipt=start_round(db,rounds.preview(db.conn,make_round_request(db,service,contract,predecessor=previous['execution_id'])))
    with read_scope(db.conn):
        assert service.snapshot()['candidates'] == []
        with rounds.historical_scope(db.conn,None):
            assert service.snapshot()['candidates'][0]['version_id'] == old['version_id']
            assert service.eligibility(old['version_id']) == old_qualification
        assert service.snapshot()['candidates'] == []
        assert rounds.scope_id(db.conn) == receipt['round_id']


def test_carried_evidence_cannot_import_old_scientific_gap(research):
    db,service,contract=research
    receipt=start_round(db,rounds.preview(db.conn,make_round_request(db,service,contract)))
    assert rounds.allows_evidence(db.conn,'e1')
    assert not rounds.allows_gap(db.conn,'g')
    with pytest.raises(FrameworkError) as error:
        rounds.require_source_scope(db.conn,[service._evidence('e1')],[service._material('gap','g')])
    assert error.value.code == 'research_round_gap_unbound'
    assert rounds.allows_gap(db.conn,'g',round_id=None)
    assert rounds.allows_paper(db.conn,'p',round_id=receipt['round_id'])
    assert not rounds.allows_paper(db.conn,'p',round_id='round-unknown')


def test_round_freezes_review_policy_without_changing_old_meta_or_qualification(research):
    from edara.framework.research.policy import active_policy, PLAN_POLICY
    from edara.framework.research import rubrics
    db, service, contract = research
    initialize(db, service, contract)
    old_policy = active_policy(db.conn)
    old_rubric = rubrics.active(db.conn)
    old_meta = [tuple(r) for r in db.conn.execute('SELECT * FROM meta ORDER BY key')]
    receipt = start_round(db, rounds.preview(db.conn, make_round_request(db, service, contract)))
    assert receipt['review_policy_version'] == active_policy(db.conn) == PLAN_POLICY
    assert receipt['rubric_policy'] == rubrics.descriptor()
    assert rubrics.active(db.conn)['adoption_id'] == receipt['idempotency_key']
    assert rubrics.author_packet(db.conn, 'method')['criterion_ids'] == list(rubrics.QUESTIONS['method'])
    with rounds.historical_scope(db.conn, None):
        assert active_policy(db.conn) == old_policy
        assert rubrics.active(db.conn) == old_rubric
    assert [tuple(r) for r in db.conn.execute('SELECT * FROM meta ORDER BY key')] == old_meta


def test_cli_rubric_migration_retains_explicit_round_binding(research, monkeypatch, tmp_path):
    from edara.framework.research import rubrics
    from edara.framework.research.policy import PLAN_POLICY
    from edara.framework.policy.cli import _parser, _review_policy_command
    db, service, contract = research
    original = rubrics.descriptor
    # Reconstruct the explicit historical v1 start contract, then upgrade through
    # the real local CLI entry rather than bypassing execution ownership.
    with monkeypatch.context() as scope:
        scope.setattr(rubrics, 'descriptor', lambda protocol=rubrics.PROTOCOL:
            original(rubrics.LEGACY_PROTOCOL if protocol == rubrics.PROTOCOL else protocol))
        old = start_round(db, rounds.preview(db.conn, make_round_request(db, service, contract)))
    before = RuntimeService(db.conn).budget()
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=rubrics.PROTOCOL)
    assert preview['applicable'] and preview['rubric_round_id'] == old['round_id']
    path = tmp_path/'rubric-preview.json';path.write_text(json.dumps(preview))
    args = _parser().parse_args(['review-policy-apply', '--workspace', str(db.path.parent),
        '--preview-file', str(path), '--idempotency-key', 'cli-stage-adoption'])
    receipt = _review_policy_command(args)
    assert receipt['status'] == 'completed'
    assert receipt['config']['round_id'] == old['round_id']
    assert rubrics.active(db.conn)['protocol'] == rubrics.PROTOCOL
    assert RuntimeService(db.conn).budget() == before
    assert _review_policy_command(args) == receipt
    assert rounds.get(db.conn, old['round_id']) == old


@pytest.mark.parametrize('protocol', ['idea-portfolio/v1', 'candidate-comparison/v2'])
def test_round_preserves_portfolio_actions(research, protocol):
    db, service, contract = research
    from edara.framework.policy.science_models import design_actions, MandatePolicy
    portfolio = {'protocol': protocol}
    science = PolicyScienceService(db.conn)
    current = science.mandate()
    policy = {k: current[k] for k in MandatePolicy.model_fields if k in current}
    from edara.framework.research.idea_portfolio import parse_config
    policy.update(idea_portfolio=parse_config(portfolio).model_dump(mode='json'),
                  candidate_target=2 if protocol.endswith('/v2') else 3, candidate_max=3,
                  allowed_actions=list(design_actions(portfolio)))
    with db.transaction():
        science._save_mandate({**policy, 'topic_contract_version': contract['version_id']}, current['mandate_version'])
    receipt = start_round(db, rounds.preview(db.conn, make_round_request(db, service, contract)))
    adopted = science.mandate()
    assert adopted['idea_portfolio']['protocol'] == protocol
    assert adopted['allowed_actions'] == list(design_actions(portfolio))
    assert receipt['mandate_version'] == adopted['mandate_version']


def test_same_scope_missing_comparison_authority_fails_before_dispatch(research):
    db, service, contract = research
    request = make_round_request(db, service, contract)
    receipt = start_round(db, rounds.preview(db.conn, request))
    science = PolicyScienceService(db.conn)
    current = science.mandate()
    # Preserve a historical malformed mandate, rather than silently repairing it.
    from edara.framework.research.idea_portfolio import parse_config
    with db.transaction():
        science._save_mandate({**current, 'idea_portfolio':parse_config({'protocol':'candidate-comparison/v2'}).model_dump(mode='json'),
            'candidate_target':2}, current['mandate_version'])
    config = policy_config(receipt)
    with execution_scope(db, kind='policy', config=config, budget_microusd=CAP) as execution:
        with pytest.raises(FrameworkError) as denied:
            science.configure_research_tree(config, execution['execution_id'])
        assert denied.value.code == 'mandate_requirement_conflict'
