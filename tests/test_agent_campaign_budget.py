"""The approved campaign ceiling survives runs, restarts and unknown replies."""
import json
import subprocess
import sys
from decimal import Decimal

import pytest
from edara.agent.campaign_budget import CampaignLedger, create_campaign
from edara.agent.campaign_budget import policy_extends
from edara.agent.store_v2 import StateStoreError
from edara.llm.budget import LLMBudgetError


def test_output_growth_fits_money_without_creating_reservations(tmp_path):
    from types import SimpleNamespace
    from edara.agent.model_budget_state import affordable_parameters
    from edara.llm.budget import LLMBudgetLedger
    from budget_fixture import _policy, BASE_URL, MODEL
    ledger=LLMBudgetLedger(_policy(max_cost=4000),tmp_path/'budget.json')
    ledger._future_call_minimum=500
    client=SimpleNamespace(base_url=BASE_URL,model=MODEL,billing_prompt_token_upper_bound=1000,
        _build_payload=lambda *args,**kwargs:{'messages':args[0],'max_tokens':kwargs['max_tokens']})
    transport=SimpleNamespace(ledger=ledger,client=client)
    before=ledger.receipt()
    parameters=dict(max_tokens=4096,temperature=0,request_options={})
    actual=affordable_parameters(transport,{'messages':[]},'new-request',parameters,default_limit=100)
    assert 100 < actual['max_tokens'] < 4096
    assert ledger.receipt()==before
    reservation=ledger.reserve(base_url=BASE_URL,model=MODEL,input_token_upper_bound=1200,
        output_token_limit=actual['max_tokens'])
    assert ledger.attempt_record(reservation)['output_token_limit']==actual['max_tokens']
    assert ledger.receipt()['totals']['attempted_calls']==1


def campaign(path):
    prices = [dict(model=model,base_url=url,response_model_aliases=[model],
        input_cny_per_million_tokens=3,output_cny_per_million_tokens=9,
        source_url='https://offline.invalid/synthetic-prices',source_checked_on='2026-09-06')
        for model,url in [('deepseek-v4-flash','https://api.deepseek.com'),
                          ('glm-5.3-flash','https://open.bigmodel.cn/api/paas/v4'),
                          ('deepseek-v4-pro','https://api.deepseek.com')]]
    return create_campaign(path,prices=prices,conversion=dict(cny_per_usd='6.7787',
        source_url='https://offline.invalid/synthetic-conversion'))


def reserve(ledger,request='one',tokens=100):
    ledger.bind_request(request,'a'*64)
    return ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-flash',
        input_token_upper_bound=tokens,output_token_limit=tokens)


def test_followup_floor_is_not_a_charge_or_an_extra_reservation(tmp_path):
    binding = campaign(tmp_path/'campaign')
    with CampaignLedger(dict(binding,bucket='research'),scope_id='run-X4') as ledger:
        ledger.bind_request('design','a'*64)
        before = ledger.receipt()
        ledger._future_call_minimum = before['policy']['max_cost_microusd']
        with pytest.raises(LLMBudgetError,match='protected'):
            ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-flash',
                input_token_upper_bound=100,output_token_limit=100)
        assert ledger.receipt()==before
        ledger.bind_request('implementation-review','b'*64)
        ledger._future_call_minimum = 100
        ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-flash',
            input_token_upper_bound=100,output_token_limit=100)
        assert ledger.receipt()['totals']['attempted_calls']==1
        assert len(ledger.receipt()['attempts'])==1


def test_new_feedback_round_does_not_reuse_previous_review_protection():
    from edara.agent.campaign_budget import _current_experiment_round
    from edara.agent.store_v2 import StateRef
    def event(capability, sequence):
        return dict(skill_invocation=dict(capability_id=capability,
            source_state_ref=StateRef('run-test',sequence,'a'*64).as_dict()))
    old = [event('experiment.implementation.review',10),event('experiment.result.review',20)]
    assert _current_experiment_round(old)==old
    revised = old+[event('experiment.feedback.revise_proposal',30)]
    assert _current_experiment_round(revised)==[]
    current = event('experiment.implementation.review',40)
    assert _current_experiment_round(revised+[current])==[current]


def test_campaign_preserves_unknown_cost_and_separates_judge(tmp_path):
    binding=campaign(tmp_path/'campaign')
    with CampaignLedger(dict(binding,bucket='research'),scope_id='run-A') as ledger:
        saved=reserve(ledger)
        before=ledger.report()
        assert Decimal(before['remaining_cny']) < 90
        from edara.agent.campaign_budget import read_campaign_report
        raw=(tmp_path/'campaign/research.json').read_bytes()
        assert read_campaign_report(dict(binding,bucket='research'))==before
        assert (tmp_path/'campaign/research.json').read_bytes()==raw
    code='''
import json,sys
from edara.agent.campaign_budget import CampaignLedger
with CampaignLedger(json.loads(sys.argv[1]),scope_id='run-C') as ledger:
    print(json.dumps(ledger.report()))
'''
    child=subprocess.run([sys.executable,'-c',code,json.dumps(dict(binding,bucket='research'))],capture_output=True,text=True)
    assert child.returncode==0,child.stderr
    assert json.loads(child.stdout)['remaining_cny']==before['remaining_cny']
    with CampaignLedger(dict(binding,bucket='research'),scope_id='run-A') as ledger:
        assert ledger.attempt_record(saved)['status']=='billing_uncertain'
        with pytest.raises(LLMBudgetError,match='cannot be resent'):
            reserve(ledger)
        ledger.check_request(ledger.attempt_record(saved),request_id='one',request_sha256='a'*64)
        ledger.reconcile(saved,response_model='deepseek-v4-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        assert ledger.report()['attempted_calls']==1
        assert Decimal(ledger.report()['cny_upper_bound']['confirmed'])>0
    with CampaignLedger(dict(binding,bucket='research'),scope_id='run-C') as ledger:
        with pytest.raises(StateStoreError,match='another campaign request'):
            ledger.check_request(ledger.attempt_record(saved),request_id='one',request_sha256='a'*64)
        reserve(ledger)
        assert ledger.report()['attempted_calls']==2
    with CampaignLedger(dict(binding,bucket='judge'),scope_id='judge-C') as ledger:
        assert Decimal(ledger.report()['remaining_cny'])==10
        with pytest.raises(LLMBudgetError):
            reserve(ledger)
        assert ledger.report()['attempted_calls']==0


def test_campaign_single_writer_missing_ledger_and_exact_ceiling(tmp_path):
    binding=campaign(tmp_path/'campaign')
    with CampaignLedger(dict(binding,bucket='research'),scope_id='run-A') as ledger:
        with pytest.raises(StateStoreError,match='Another process'):
            CampaignLedger(dict(binding,bucket='research'),scope_id='run-C')
        with pytest.raises(LLMBudgetError):
            reserve(ledger,tokens=10000000)
        assert ledger.report()['attempted_calls']==0
    with pytest.raises(StateStoreError,match='cannot reset'):
        campaign(tmp_path/'campaign')
    (tmp_path/'campaign'/'research.json').unlink()
    with pytest.raises(StateStoreError,match='cannot reset'):
        CampaignLedger(dict(binding,bucket='research'),scope_id='run-A')


def test_campaign_policy_extension_is_monotonic_only():
    frozen = {
        'schema_version': 'edara.llm-budget-policy/v2',
        'currency': 'USD',
        'max_calls': 10,
        'max_cost_microusd': 100,
        'max_total_tokens': 1000,
        'pricing': [{
            'base_url': 'https://provider.test',
            'model': 'model',
            'response_model_aliases': ['model'],
            'input_microusd_per_million_tokens': 1,
            'output_microusd_per_million_tokens': 2,
            'source_checked_on': '2026-09-01',
            'source_url': 'https://provider.test/pricing',
        }],
    }
    expanded = {
        **frozen,
        'max_calls': 20,
        'max_cost_microusd': 200,
        'max_total_tokens': 2000,
    }
    assert policy_extends(frozen, expanded)
    assert not policy_extends(frozen, {**expanded, 'max_calls': 5})
    changed_price = {
        **expanded,
        'pricing': [{
            **frozen['pricing'][0],
            'input_microusd_per_million_tokens': 2,
        }],
    }
    assert not policy_extends(frozen, changed_price)


def test_campaign_buckets_run_in_parallel_but_keep_writers_and_maintenance_exclusive(tmp_path):
    from edara.agent.campaign_budget import _file_lock, _lock
    binding = campaign(tmp_path/'campaign')
    child_code = '''
import json,sys
from edara.agent.campaign_budget import CampaignLedger
with CampaignLedger(json.loads(sys.argv[1]),scope_id='independent-judge') as ledger:
    ledger.bind_request('judge-request','b'*64)
    call=ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-pro',
        input_token_upper_bound=100,output_token_limit=100)
    ledger.reconcile(call,response_model='deepseek-v4-pro',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    print(json.dumps(ledger.report()))
'''
    with CampaignLedger(dict(binding,bucket='research'),scope_id='research') as ledger:
        reserve(ledger)
        before = ledger.receipt()
        child = subprocess.run([sys.executable,'-c',child_code,json.dumps(dict(binding,bucket='judge'))],
                               capture_output=True,text=True)
        assert child.returncode == 0, child.stderr
        assert json.loads(child.stdout)['attempted_calls'] == 1
        assert ledger.receipt() == before
        with pytest.raises(StateStoreError,match='Another process'):
            CampaignLedger(dict(binding,bucket='research'),scope_id='other-research')
        with pytest.raises(StateStoreError,match='Another process'):
            _lock(tmp_path/'campaign')
        # A frozen old writer holds this exact exclusive byte for its whole run.
        with pytest.raises(StateStoreError,match='Another process'):
            _file_lock(tmp_path/'campaign/.budget.lock')
    with _file_lock(tmp_path/'campaign/.budget.lock'):
        for bucket in ('research','judge'):
            with pytest.raises(StateStoreError,match='Another process'):
                CampaignLedger(dict(binding,bucket=bucket),scope_id='new-writer')
    with _lock(tmp_path/'campaign'):
        for bucket in ('research','judge'):
            with pytest.raises(StateStoreError,match='Another process'):
                CampaignLedger(dict(binding,bucket=bucket),scope_id='during-maintenance')
    with CampaignLedger(dict(binding,bucket='judge'),scope_id='judge-restart') as ledger:
        assert ledger.report()['attempted_calls'] == 1


def _judge_amendment_price():
    return dict(model='deepseek-flash',base_url='https://api.deepseek.com',
        response_model_aliases=['deepseek-flash'],input_cny_per_million_tokens='2.03361',
        output_cny_per_million_tokens='8.13444',source_url='https://api-docs.deepseek.com/quick_start/pricing/',
        source_checked_on='2026-09-12')


def test_unused_judge_model_change_preserves_original_budget_and_receipt(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import amend_unused_judge_model, read_campaign_report
    binding = dict(campaign(tmp_path/'campaign'),bucket='judge')
    root = tmp_path/'campaign'
    original = (root/'judge.json').read_bytes()
    research = (root/'research.json').read_bytes()
    manifest = (root/'campaign.json').read_bytes()
    amendment = amend_unused_judge_model(binding,price=_judge_amendment_price(),
        expected_receipt_sha256=hashlib.sha256(original).hexdigest(),reason='User selected V4.1 Flash for preliminary scoring.')
    snapshot = root/'judge-model-amendments'/(amendment['previous_receipt_sha256']+'.receipt.json')
    assert snapshot.read_bytes() == original
    with CampaignLedger(binding,scope_id='arac-diagnostic') as ledger:
        receipt = ledger.receipt()
        previous = json.loads(original)
        assert {k:v for k,v in receipt['policy'].items() if k!='pricing'} == {
            k:v for k,v in previous['policy'].items() if k!='pricing'}
        assert receipt['attempts'] == previous['attempts'] == []
        assert receipt['totals'] == previous['totals']
        assert Decimal(ledger.report()['remaining_cny']) == 10
        ledger.bind_request('score','c'*64)
        call = ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-flash',
            input_token_upper_bound=100,output_token_limit=100)
        ledger.reconcile(call,response_model='deepseek-flash',prompt_tokens=20,completion_tokens=10,total_tokens=30)
        saved = ledger.report()
        ledger.bind_request('old-model','d'*64)
        with pytest.raises(LLMBudgetError,match='not present'):
            ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-pro',
                input_token_upper_bound=100,output_token_limit=100)
        assert ledger.report() == saved
    with CampaignLedger(binding,scope_id='new-process') as ledger:
        assert ledger.report() == saved
        with pytest.raises(LLMBudgetError,match='cannot be resent'):
            ledger.scope_id='arac-diagnostic'
            ledger.bind_request('score','c'*64)
            ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-flash',
                input_token_upper_bound=100,output_token_limit=100)
    assert (root/'research.json').read_bytes() == research
    assert (root/'campaign.json').read_bytes() == manifest
    assert read_campaign_report(binding) == saved
    snapshot.write_bytes(original+b' ')
    with pytest.raises(StateStoreError,match='snapshot changed'):
        read_campaign_report(binding)


@pytest.mark.parametrize('bucket',['research','judge'])
def test_judge_model_amendment_requires_no_active_bucket(tmp_path,bucket):
    import hashlib
    from edara.agent.campaign_budget import amend_unused_judge_model
    binding = campaign(tmp_path/'campaign')
    path = tmp_path/'campaign/judge.json'
    raw = path.read_bytes()
    with CampaignLedger(dict(binding,bucket=bucket),scope_id='active'):
        with pytest.raises(StateStoreError,match='Another process'):
            amend_unused_judge_model(dict(binding,bucket='judge'),price=_judge_amendment_price(),
                expected_receipt_sha256=hashlib.sha256(raw).hexdigest(),reason='Authorized selection')
    assert path.read_bytes() == raw


def test_judge_model_amendment_rejects_stale_used_and_altered_records(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import amend_unused_judge_model, read_campaign_report
    from edara.llm.budget import policy_sha256
    binding = dict(campaign(tmp_path/'campaign'),bucket='judge')
    path = tmp_path/'campaign/judge.json'
    raw = path.read_bytes()
    args = dict(price=_judge_amendment_price(),expected_receipt_sha256=hashlib.sha256(raw).hexdigest(),
                reason='Authorized selection')
    with pytest.raises(StateStoreError,match='changed before'):
        amend_unused_judge_model(binding,**{**args,'expected_receipt_sha256':'0'*64})
    with pytest.raises(StateStoreError,match='authorized exact model'):
        amend_unused_judge_model(binding,**{**args,'price':{**args['price'],'model':'different'}})
    assert path.read_bytes() == raw
    with CampaignLedger(binding,scope_id='already-used') as ledger:
        ledger.bind_request('old-probe','e'*64)
        ledger.reserve(base_url='https://api.deepseek.com',model='deepseek-v4-pro',
            input_token_upper_bound=100,output_token_limit=100)
    used = path.read_bytes()
    with pytest.raises(StateStoreError,match='unused original ledger'):
        amend_unused_judge_model(binding,**{**args,'expected_receipt_sha256':hashlib.sha256(used).hexdigest()})
    assert path.read_bytes() == used
    # A separate unused fixture verifies the amendment cannot become extra funds.
    other = dict(campaign(tmp_path/'unused'),bucket='judge')
    untouched = (tmp_path/'unused/judge.json').read_bytes()
    amendment = amend_unused_judge_model(other,**{**args,'expected_receipt_sha256':hashlib.sha256(untouched).hexdigest()})
    record = tmp_path/'unused/judge-model-amendments'/(policy_sha256(amendment['target_policy'])+'.json')
    amendment['budget_fen'] += 1
    record.write_text(json.dumps(amendment),encoding='utf-8')
    with pytest.raises(StateStoreError,match='bound amendment'):
        read_campaign_report(other)


def test_native_runs_share_campaign_without_reset_and_release_failed_assembly(tmp_path,monkeypatch):
    import importlib.metadata
    from edara.agent import runtime
    from edara.agent.runtime_config import template
    from edara.agent.campaign_budget import campaign_policy
    from edara.agent.policy import SKILL_SELECTION_SCHEMA
    from edara.llm.client import LLMClient
    binding=dict(campaign(tmp_path/'campaign'),bucket='research')
    config=template('evidence-prefix')
    config['campaign']=binding
    config['billing_policy']=campaign_policy(json.loads((tmp_path/'campaign/campaign.json').read_bytes()),'research')
    config['hard_budget']['max_cost_microusd']=config['billing_policy']['max_cost_microusd']
    config['memory']['mode']='lexical_baseline'
    (tmp_path/'parser').mkdir()
    config['parser']['artifacts_path']=str(tmp_path/'parser')
    from edara.stage1_docling import PARSER_RESOURCE_FILES, DOCLING_REQUESTED_VERSION
    import hashlib
    entries=[]
    for name in PARSER_RESOURCE_FILES:
        path=tmp_path/'parser'/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'synthetic unused parser resource')
        entries.append(dict(path=name,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest=tmp_path/'parser'/'resource-manifest.json'
    manifest.write_text(json.dumps(dict(docling_version=DOCLING_REQUESTED_VERSION,files=entries)))
    config['parser']['resource_manifest_sha256']=hashlib.sha256(manifest.read_bytes()).hexdigest()
    topic=tmp_path/'topic.md';topic.write_text('Synthetic topic',encoding='utf-8')
    original_version=importlib.metadata.version
    monkeypatch.setattr(importlib.metadata,'version',lambda name:'2.113.0' if name=='docling' else original_version(name))
    monkeypatch.setenv('DEEPSEEK_API_KEY','synthetic-not-a-secret')
    sends=[]
    from edara.agent import connection_recovery
    clock=[1000.0]
    recovery_type=connection_recovery.ConnectionRecovery
    monkeypatch.setattr(connection_recovery,'ConnectionRecovery',lambda s,k:recovery_type(s,k,clock=lambda:clock[0]))
    interrupted=[False]
    def send(client,request,endpoint,trace=None):
        if trace is not None:
            trace.recovery.before_attempt()
            if not interrupted[0]:
                interrupted[0]=True
                trace.recovery.finish('failed',TimeoutError('synthetic pre-send timeout'))
                raise KeyboardInterrupt()
            trace.recovery.finish('success')
            trace.before_write()
        payload=json.loads(request.data)
        query=json.loads(payload['messages'][1]['content'])['query']
        view=json.loads(query.split('<policy_view>\n')[1].split('\n</policy_view>')[0])
        action=next(a for a in view['legal_actions'] if a['action_type']=='pause')
        decision=dict(schema_version=SKILL_SELECTION_SCHEMA,
            capability_id=action['capability_id'],reason_code='offline_pause',material_ids=[],research_intent=None)
        sends.append(payload)
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def read(self):
                return json.dumps(dict(model=payload['model'],choices=[{'message':{'content':json.dumps(decision)}}],
                    usage=dict(prompt_tokens=100,completion_tokens=50,total_tokens=150))).encode()
        return Response()
    monkeypatch.setattr(LLMClient,'_open_live',send)
    for name in ('run-A','run-C'):
        if name=='run-A':
            with runtime.create_run(tmp_path/name,topic_path=topic,config=config,target='evidence-prefix') as task:
                with pytest.raises(KeyboardInterrupt):task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                assert task.policy.transport.ledger.report()['attempted_calls']==1
                pending=task.policy.last_call_id
                deadline=task.store.view().get('connection_recovery',pending)['deadline']
            clock[0]=deadline+1
            with runtime.resume_run(tmp_path/name) as task:
                task.loop.step(created_at=runtime.now(),policy_model=task.policy)
                assert task.loop.status()['status']=='paused'
                assert task.policy.transport.ledger.report()['attempted_calls']==1
                assert task.store.view().get('connection_recovery',pending)['deadline']==deadline
            continue
        with runtime.create_run(tmp_path/name,topic_path=topic,config=config,target='evidence-prefix') as task:
            initial=task.store.head()
            task.loop.step(created_at=runtime.now(),policy_model=task.policy)
            assert task.loop.status()['status']=='paused'
            assert task.policy.transport.ledger.permits_store(task.store)
            from edara.agent.run_control import remaining_budget
            assert remaining_budget(task.store.view(initial))['cost_microusd']==config['hard_budget']['max_cost_microusd']
            assert 0<remaining_budget(task.store.view())['cost_microusd']<config['hard_budget']['max_cost_microusd']
    assert len(sends)==2
    assert LLMClient._budget_ledger is None
    with CampaignLedger(binding,scope_id='inspection') as ledger:
        assert ledger.report()['attempted_calls']==2
    from edara.agent.research_model_ports import GLMEvidenceReviewer
    monkeypatch.setattr(GLMEvidenceReviewer,'__init__',lambda *a,**k:(_ for _ in ()).throw(ValueError('synthetic assembly failure')))
    with pytest.raises(ValueError,match='synthetic assembly failure'):
        runtime.create_run(tmp_path/'failed',topic_path=topic,config=config,target='evidence-prefix')
    assert LLMClient._budget_ledger is None
    with CampaignLedger(binding,scope_id='inspection') as ledger:
        assert ledger.report()['attempted_calls']==2


def test_authorized_response_estimate_preserves_old_calls_and_uncertain_reserves(tmp_path):
    from edara.llm.budget import RESPONSE_MODEL_EXCEPTION, validate_budget_receipt
    import copy
    binding = dict(campaign(tmp_path/'campaign'),bucket='research')
    with CampaignLedger(binding,scope_id='old') as ledger:
        old = reserve(ledger)
        with pytest.raises(LLMBudgetError,match='differs from policy'):
            ledger.reconcile(old,response_model='deepseek-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        previous = ledger.receipt()
    manifest = (tmp_path/'campaign/campaign.json').read_bytes()
    with CampaignLedger(binding,scope_id='new',response_model_exception=RESPONSE_MODEL_EXCEPTION) as ledger:
        new = reserve(ledger)
        ledger.reconcile(new,response_model='deepseek-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        receipt = ledger.receipt()
        assert receipt['attempts'][0] == previous['attempts'][0]
        assert receipt['policy'] == previous['policy']
        assert receipt['attempts'][1]['status']=='estimated'
        assert receipt['attempts'][1]['response_model']=='deepseek-flash'
        assert receipt['totals']['charged_tokens']==previous['totals']['charged_tokens']+7
        validate_budget_receipt(receipt)
        assert Decimal(ledger.report()['authorized_model_estimate_cny']) > 0
        bad = copy.deepcopy(receipt)
        bad['attempts'][1]['response_model']='another-model'
        with pytest.raises(LLMBudgetError): validate_budget_receipt(bad)
        bad = copy.deepcopy(receipt)
        del bad['attempts'][1]['response_model_exception']
        with pytest.raises(LLMBudgetError): validate_budget_receipt(bad)
        bad = copy.deepcopy(receipt)
        bad['schema_version']='edara.llm-budget-receipt/v2'
        with pytest.raises(LLMBudgetError): validate_budget_receipt(bad)
    with CampaignLedger(binding,scope_id='reopened') as ledger:
        assert ledger.receipt()==receipt
        denied=reserve(ledger,request='without-new-authorization')
        with pytest.raises(LLMBudgetError,match='differs from policy'):
            ledger.reconcile(denied,response_model='deepseek-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    assert (tmp_path/'campaign/campaign.json').read_bytes()==manifest
    with pytest.raises(StateStoreError):
        CampaignLedger(dict(binding,bucket='judge'),scope_id='judge',response_model_exception=RESPONSE_MODEL_EXCEPTION)


def test_campaign_limit_extension_preserves_money_and_history(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import extend_campaign_limits, read_campaign_report
    from edara.llm.budget import RESPONSE_MODEL_EXCEPTION, validate_budget_receipt
    binding = dict(campaign(tmp_path/'campaign'), bucket='research')
    root = tmp_path/'campaign'
    with CampaignLedger(binding,scope_id='first',response_model_exception=RESPONSE_MODEL_EXCEPTION) as ledger:
        paid = reserve(ledger,'paid')
        ledger.reconcile(paid,response_model='deepseek-v4-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        estimated = reserve(ledger,'estimated')
        ledger.reconcile(estimated,response_model='deepseek-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        unknown = reserve(ledger,'unknown')
        with pytest.raises(LLMBudgetError):
            ledger.reconcile(unknown,response_model='unapproved',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    original = (root/'research.json').read_bytes()
    previous = json.loads(original)
    manifest,judge = (root/'campaign.json').read_bytes(),(root/'judge.json').read_bytes()
    amendment = extend_campaign_limits(binding,max_calls=10000,max_total_tokens=100000000,
        expected_receipt_sha256=hashlib.sha256(original).hexdigest(),reason='Authorized larger operational limits.')
    snapshot = root/'limit-amendments'/(amendment['previous_receipt_sha256']+'.receipt.json')
    assert snapshot.read_bytes() == original
    with CampaignLedger(binding,scope_id='next',response_model_exception=RESPONSE_MODEL_EXCEPTION) as ledger:
        current = ledger.receipt()
        assert current['attempts'] == previous['attempts']
        assert current['totals'] == previous['totals']
        assert current['policy']['pricing'] == previous['policy']['pricing']
        assert current['policy']['max_cost_microusd'] == previous['policy']['max_cost_microusd']
        validate_budget_receipt(current)
        before = ledger.report()
        with pytest.raises(LLMBudgetError) as error:
            reserve(ledger,'cannot-spend-more-money',tokens=10000000)
        assert error.value.limit == 'cost' and ledger.report() == before
        next_call = reserve(ledger,'next')
        assert next_call.reservation_id == 'call-0004'
        ledger.reconcile(next_call,response_model='deepseek-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    assert (root/'campaign.json').read_bytes() == manifest
    assert (root/'judge.json').read_bytes() == judge
    assert read_campaign_report(binding)['attempted_calls'] == 4
    assert read_campaign_report(binding)['operational_limits']['max_calls'] == 10000
    # Historical snapshots are required to authorize the changed current limits.
    snapshot.write_bytes(original+b' ')
    with pytest.raises(StateStoreError,match='snapshot changed'):
        read_campaign_report(binding)


@pytest.mark.parametrize('additional',[0,10000])
def test_campaign_limit_extension_rejects_drift_and_active_reservations(tmp_path,additional):
    import hashlib
    from edara.agent.campaign_budget import extend_campaign_limits
    binding = dict(campaign(tmp_path/'campaign'),bucket='research')
    path = tmp_path/'campaign/research.json'
    with CampaignLedger(binding,scope_id='active') as ledger:
        reserve(ledger)
    raw = path.read_bytes()
    kwargs = dict(max_calls=10000,max_total_tokens=100000000,
                  expected_receipt_sha256=hashlib.sha256(raw).hexdigest(),reason='Authorized test change.',
                  additional_budget_fen=additional)
    with pytest.raises(StateStoreError,match='active reservation'):
        extend_campaign_limits(binding,**kwargs)
    with pytest.raises(StateStoreError,match='changed before'):
        extend_campaign_limits(binding,**{**kwargs,'expected_receipt_sha256':'0'*64})
    assert path.read_bytes() == raw
    assert not (tmp_path/'campaign/limit-amendments').exists()


def test_research_funding_addition_preserves_prior_allocation_and_attempts(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import extend_campaign_limits,read_campaign_report
    binding = dict(campaign(tmp_path/'campaign'),bucket='research')
    root = tmp_path/'campaign'
    with CampaignLedger(binding,scope_id='old') as ledger:
        paid=reserve(ledger,'paid')
        ledger.reconcile(paid,response_model='deepseek-v4-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
        unknown=reserve(ledger,'unknown')
        with pytest.raises(LLMBudgetError):
            ledger.reconcile(unknown,response_model='unapproved',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    def amend(additional=0,calls=9000):
        raw=(root/'research.json').read_bytes()
        return extend_campaign_limits(binding,max_calls=calls,max_total_tokens=100000000,
            expected_receipt_sha256=hashlib.sha256(raw).hexdigest(),reason='Explicit offline operator authorization.',
            additional_budget_fen=additional)
    amend()  # A pre-existing v1 operational amendment remains verifiable.
    original=(root/'research.json').read_bytes();before=read_campaign_report(binding)
    manifest=(root/'campaign.json').read_bytes();judge=(root/'judge.json').read_bytes()
    addition=amend(10000)
    assert addition['schema_version']=='edara.campaign-limit-amendment/v2'
    assert (addition['previous_budget_fen'],addition['target_budget_fen'])==(9000,19000)
    assert (root/'limit-amendments'/(addition['previous_receipt_sha256']+'.receipt.json')).read_bytes()==original
    with CampaignLedger(binding,scope_id='new') as ledger:
        receipt=ledger.receipt();after=ledger.report()
        assert after['budget_fen']==19000
        assert Decimal(after['remaining_cny'])-Decimal(before['remaining_cny'])==100
        assert after['cny_upper_bound']==before['cny_upper_bound']
        assert receipt['attempts']==json.loads(original)['attempts']
        assert receipt['totals']==json.loads(original)['totals']
        assert receipt['policy']['pricing']==json.loads(original)['policy']['pricing']
        with pytest.raises(StateStoreError,match='Another process'):
            amend(10000)
    with pytest.raises(StateStoreError,match='changed before'):
        extend_campaign_limits(binding,max_calls=10000,max_total_tokens=100000000,
            expected_receipt_sha256=hashlib.sha256(original).hexdigest(),reason='Same stale approval',additional_budget_fen=10000)
    # A later operational change does not lose the appended CNY authority.
    amend(calls=10000)
    code='from edara.agent.campaign_budget import CampaignLedger;import json,sys\nwith CampaignLedger(json.loads(sys.argv[1]),scope_id="restart") as ledger: print(json.dumps(ledger.report()))'
    child=subprocess.run([sys.executable,'-c',code,json.dumps(binding)],capture_output=True,text=True)
    assert child.returncode==0,child.stderr
    assert json.loads(child.stdout)['budget_fen']==19000
    assert (root/'campaign.json').read_bytes()==manifest and (root/'judge.json').read_bytes()==judge
    from edara.llm.budget import policy_sha256
    path=root/'limit-amendments'/(policy_sha256(addition['target_policy'])+'.json')
    addition['target_budget_fen']+=1
    path.write_text(json.dumps(addition),encoding='utf-8')
    with pytest.raises(StateStoreError,match='explicit addition'):
        read_campaign_report(binding)


@pytest.mark.parametrize('additional',[-1,True,1.5])
def test_research_funding_rejects_invalid_amount(tmp_path,additional):
    import hashlib
    from edara.agent.campaign_budget import extend_campaign_limits
    binding=dict(campaign(tmp_path/'campaign'),bucket='research')
    path=tmp_path/'campaign/research.json';original=path.read_bytes()
    with pytest.raises(StateStoreError,match='integer number of fen'):
        extend_campaign_limits(binding,max_calls=10000,max_total_tokens=100000000,
            expected_receipt_sha256=hashlib.sha256(original).hexdigest(),reason='Invalid amount',additional_budget_fen=additional)
    assert path.read_bytes()==original


@pytest.mark.parametrize('limit',['calls','tokens','cost'])
def test_aggregate_budget_errors_identify_exhausted_dimension(tmp_path,limit):
    from edara.llm.budget import LLMBudgetLedger
    binding = campaign(tmp_path/'campaign')
    source = json.loads((tmp_path/'campaign/research.json').read_bytes())['policy']
    fields = dict(calls='max_calls',tokens='max_total_tokens',cost='max_cost_microusd')
    source[fields[limit]] = 1
    ledger = LLMBudgetLedger(source,tmp_path/'synthetic-receipt.json')
    kwargs = dict(base_url='https://api.deepseek.com',model='deepseek-v4-flash',
                  input_token_upper_bound=100,output_token_limit=100)
    if limit == 'calls':
        first=ledger.reserve(**kwargs)
        ledger.reconcile(first,response_model='deepseek-v4-flash',prompt_tokens=5,completion_tokens=2,total_tokens=7)
    with pytest.raises(LLMBudgetError) as error:
        ledger.reserve(**kwargs)
    assert error.value.code == 'budget_exhausted' and error.value.limit == limit

def test_partitioned_review_protection_tracks_bound_remaining_calls(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.campaign_budget import _implementation_review_calls
    from edara.agent import experiment_review_context as review_context
    captured = []
    def inputs(call, read, read_blob):
        captured.append(call['inputs'])
        return call['inputs']
    monkeypatch.setattr(review_context, 'implementation_review_inputs', inputs)
    monkeypatch.setattr(review_context, 'implementation_review_parts', lambda value: [dict()] * 4)
    implementation = dict(execution_card_sha256='card', experiment_plan_sha256='plan', method_sha256='method')
    view = SimpleNamespace(reference=lambda collection, digest: digest,
                           read_object=lambda ref: implementation, read_blob=lambda ref: b'')
    active = dict(skill_spec=dict(skill_version='v3'),
                  invocation=dict(capability_id='experiment.implementation.review',
                                  inputs=dict(implementation_sha256='code', checker_sha256='checker')))
    assert _implementation_review_calls(view, {}, [], active, 'inv:model:scientific_reviewer:0') == 3
    assert _implementation_review_calls(view, {}, [], active, 'inv:model:scientific_reviewer:2') == 1
    assert _implementation_review_calls(view, {}, [], active, 'inv:model:scientific_reviewer:3') == 0
    active['skill_spec']['skill_version'] = 'v2'
    assert _implementation_review_calls(view, {}, [], active, 'inv:model:scientific_reviewer:0') == 0
    history = [dict(skill_invocation=dict(plan_node_id=node), skill_result=dict(outputs=output))
               for node, output in [('code-node',dict(implementation_sha256='code')),
                                    ('checker-node',dict(checker_sha256='checker'))]]
    plan = dict(review=dict(capability_id='experiment.implementation.review', state='ready',
                            dependencies=['code-node','checker-node']))
    assert _implementation_review_calls(view, plan, history, None, 'policy:next') == 4
    assert captured[-1] == dict(implementation, implementation_sha256='code', checker_sha256='checker')
    # Checker-only re-review finds its unchanged code through explicit ancestry.
    plan['review']['dependencies'] = ['checker-node']
    plan['checker-node'] = dict(capability_id='experiment.checker.generate',state='verified',dependencies=['code-node'])
    assert _implementation_review_calls(view, plan, history, None, 'policy:recheck') == 4
    assert _implementation_review_calls(view, {}, [], None, 'policy:early') == 1



def test_partitioned_result_protection_keeps_synthesis_and_uses_frozen_groups(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.campaign_budget import _result_review_calls
    from edara.agent import experiment_review_context as context
    captured = []
    values = {'measurement': dict(execution_card_sha256='card'), 'card': dict(design='fixed'),
              'raw-result': dict(execution_card_sha256='card'),
              'verified-result': dict(execution_card_sha256='card')}
    view = SimpleNamespace(reference=lambda collection, digest: digest if digest in values else None,
                           read_object=lambda ref: values[ref], read_blob=lambda ref: b'')
    def inputs(call, read, blob):
        captured.append(call['inputs'])
        return read(call['inputs']['experiment_result_sha256'])
    monkeypatch.setattr(context, 'result_review_inputs', inputs)
    monkeypatch.setattr(context, 'result_review_parts', lambda value: [dict()] * 4)
    def estimate(plan, card):
        assert plan == values['measurement'] and card == values['card']
        return 7
    monkeypatch.setattr(context, 'result_review_call_bound', estimate)
    active = dict(skill_spec=dict(skill_version='v2'),
                  invocation=dict(capability_id='experiment.result.review',
                                  inputs=dict(experiment_result_sha256='verified-result')))
    assert _result_review_calls(view, [], active, 'inv:model:scientific_reviewer:0') == 4
    assert _result_review_calls(view, [], active, 'inv:model:scientific_reviewer:3') == 1
    assert _result_review_calls(view, [], active, 'inv:model:scientific_reviewer:4') == 0
    active['skill_spec']['skill_version'] = 'v1'
    assert _result_review_calls(view, [], active, 'inv:model:scientific_reviewer:0') == 0
    history = [dict(skill_result=dict(outputs=dict(measurement_plan_sha256='measurement')))]
    assert _result_review_calls(view, history, None, 'policy:before-data') == 7
    history += [dict(skill_result=dict(outputs=dict(experiment_result_sha256=key)))
                for key in ('raw-result', 'verified-result')]
    assert _result_review_calls(view, history, None, 'policy:after-verification') == 5
    assert captured[-1]['experiment_result_sha256'] == 'verified-result'
    assert _result_review_calls(view, [], None, 'policy:before-plan') == 1
    monkeypatch.setattr(context, 'result_review_parts', lambda value: [dict()])
    assert _result_review_calls(view, history, None, 'policy:small-result') == 1
