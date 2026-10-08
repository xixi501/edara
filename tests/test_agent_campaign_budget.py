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


def test_usd_campaign_is_shared_across_runs_and_local_comparison_is_capped(tmp_path):
    from edara.agent.campaign_budget import create_usd_campaign
    from budget_fixture import _policy, BASE_URL, MODEL
    binding = create_usd_campaign(tmp_path/'usd', policy=_policy(max_cost=20000000),
        scope_limits_microusd={'local-comparison': 100})
    with CampaignLedger(binding, scope_id='local-comparison') as ledger:
        ledger.bind_request('comparison-a', 'a'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=50, output_token_limit=10)
        ledger.bind_request('comparison-b', 'b'*64)
        with pytest.raises(LLMBudgetError, match='sub-allocation'):
            ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=50, output_token_limit=10)
        charged = ledger.report()['charged_cost_microusd']
    with CampaignLedger(binding, scope_id='research-run-a') as ledger:
        assert ledger.report()['charged_cost_microusd'] == charged
        ledger.bind_request('subject-observation', 'c'*64)
        ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        total = ledger.report()['charged_cost_microusd']
        assert total > charged
    with CampaignLedger(binding, scope_id='research-run-b') as ledger:
        assert ledger.report()['charged_cost_microusd'] == total
        assert ledger.attempt_record(reservation)['status'] == 'billing_uncertain'
    with pytest.raises(StateStoreError, match='cannot reset'):
        create_usd_campaign(tmp_path/'usd', policy=_policy(max_cost=20000000), scope_limits_microusd={})


def test_output_growth_fits_money_without_creating_reservations(tmp_path):
    from types import SimpleNamespace
    from edara.agent.model_budget_state import affordable_parameters
    from edara.llm.budget import LLMBudgetLedger
    from budget_fixture import _policy, BASE_URL, MODEL
    ledger=LLMBudgetLedger(_policy(max_cost=4000),tmp_path/'budget.json')
    client=SimpleNamespace(base_url=BASE_URL,model=MODEL,billing_prompt_token_upper_bound=1200,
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
    appended = {
        **frozen,
        'pricing': [*frozen['pricing'], {
            'base_url': 'https://api.deepseek.com',
            'model': 'deepseek-flash',
            'response_model_aliases': ['deepseek-flash'],
            'input_microusd_per_million_tokens': 3,
            'output_microusd_per_million_tokens': 4,
            'source_checked_on': '2026-09-25',
            'source_url': 'https://api.deepseek.com/pricing',
        }],
    }
    assert policy_extends(frozen, appended)
    assert not policy_extends(appended, frozen)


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
        from edara.agent.research_memory import context_query
        view=json.loads(context_query(payload))['policy_view']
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


def test_research_model_amendment_appends_current_identity_without_rewriting_history(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import amend_research_model, read_campaign_report
    binding = dict(campaign(tmp_path/'campaign'), bucket='research')
    root = tmp_path/'campaign'
    manifest = (root/'campaign.json').read_bytes()
    with CampaignLedger(binding, scope_id='old') as ledger:
        old = reserve(ledger, 'old')
        ledger.reconcile(old, response_model='deepseek-v4-flash', prompt_tokens=5,
                         completion_tokens=2, total_tokens=7)
    original = (root/'research.json').read_bytes()
    previous = json.loads(original)
    price = dict(
        model='deepseek-flash', base_url='https://api.deepseek.com',
        response_model_aliases=['deepseek-flash'],
        input_cny_per_million_tokens='2.03361',
        output_cny_per_million_tokens='8.13444',
        source_url='https://api-docs.deepseek.com/quick_start/pricing/',
        source_checked_on='2026-09-25',
    )
    amendment = amend_research_model(
        binding, price=price, expected_receipt_sha256=hashlib.sha256(original).hexdigest(),
        reason='Official DeepSeek pricing now names the served model deepseek-flash.',
    )
    snapshot = root/'research-model-amendments'/(amendment['previous_receipt_sha256']+'.receipt.json')
    assert snapshot.read_bytes() == original
    assert (root/'campaign.json').read_bytes() == manifest
    with CampaignLedger(binding, scope_id='new') as ledger:
        current = ledger.receipt()
        assert current['attempts'] == previous['attempts']
        assert current['totals'] == previous['totals']
        assert {row['model'] for row in current['policy']['pricing']} == {
            'deepseek-v4-flash', 'deepseek-flash', 'glm-5.3-flash'}
        ledger.bind_request('new-model', 'b'*64)
        call = ledger.reserve(base_url='https://api.deepseek.com', model='deepseek-flash',
                              input_token_upper_bound=100, output_token_limit=100)
        ledger.reconcile(call, response_model='deepseek-flash', prompt_tokens=20,
                         completion_tokens=10, total_tokens=30)
        assert ledger.attempt_record(call)['status'] == 'completed'
        assert ledger.attempt_record(call)['response_model'] == 'deepseek-flash'
        saved = ledger.report()
    assert read_campaign_report(binding) == saved
    with pytest.raises(StateStoreError, match='already'):
        amend_research_model(
            binding, price=price, expected_receipt_sha256=hashlib.sha256((root/'research.json').read_bytes()).hexdigest(),
            reason='Duplicate amendment')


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


def test_usd_pricing_amendment_preserves_funding_and_old_attempts(tmp_path, monkeypatch):
    import hashlib
    from edara.agent.campaign_budget import create_usd_campaign, read_campaign_report
    from edara.agent.campaign_pricing import amend_usd_campaign_pricing
    from budget_fixture import _policy, BASE_URL, MODEL
    binding = create_usd_campaign(tmp_path/'usd', policy=_policy(max_cost=20000000),
        scope_limits_microusd={'local-comparison':100})
    root = tmp_path/'usd'
    manifest = (root/'campaign.json').read_bytes()
    with CampaignLedger(binding, scope_id='prior-run') as ledger:
        ledger.bind_request('old-call', 'a'*64)
        old_call = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=50, output_token_limit=10)
        ledger.retain_uncertain(old_call, 'provider_error')
    before = (root/'research.json').read_bytes()
    old = json.loads(before)
    price = dict(old['policy']['pricing'][0], base_url='https://second.invalid/api/v1', model='second',
        response_model_aliases=['second'])
    arguments = dict(price=price, expected_receipt_sha256=hashlib.sha256(before).hexdigest(),
        reason='Explicit user-requested provider change.')
    import edara.agent.campaign_pricing as implementation
    write = implementation.atomic_write_json
    def interrupt(path, value):
        if path == root/'research.json': raise OSError('before atomic commit')
        return write(path, value)
    monkeypatch.setattr(implementation, 'atomic_write_json', interrupt)
    with pytest.raises(OSError, match='before atomic commit'):
        amend_usd_campaign_pricing(binding, **arguments)
    assert (root/'research.json').read_bytes() == before
    monkeypatch.setattr(implementation, 'atomic_write_json', write)
    amendment = amend_usd_campaign_pricing(binding, **arguments)
    assert (root/'campaign.json').read_bytes() == manifest
    assert (root/'pricing-amendments'/(arguments['expected_receipt_sha256']+'.receipt.json')).read_bytes() == before
    with CampaignLedger(binding, scope_id='new-run') as ledger:
        assert ledger.receipt()['attempts'] == old['attempts']
        assert ledger.receipt()['totals'] == old['totals']
        assert ledger.receipt()['policy']['max_cost_microusd'] == 20000000
        ledger.bind_request('new-call', 'b'*64)
        r = ledger.reserve(base_url=price['base_url'], model=price['model'], input_token_upper_bound=5, output_token_limit=2)
        ledger.reconcile(r, response_model=price['model'], prompt_tokens=5, completion_tokens=2, total_tokens=7)
    report = read_campaign_report(binding)
    assert report['attempted_calls'] == 2
    assert report['scope_limits_microusd'] == {'local-comparison':100}
    assert amendment['target_policy']['pricing'][:-1] == old['policy']['pricing']
    with pytest.raises(StateStoreError, match='receipt changed'):
        amend_usd_campaign_pricing(binding, **arguments)
    current = (root/'research.json').read_bytes()
    duplicate = dict(arguments, expected_receipt_sha256=hashlib.sha256(current).hexdigest())
    with pytest.raises(LLMBudgetError):
        amend_usd_campaign_pricing(binding, **duplicate)
    assert (root/'research.json').read_bytes() == current
    # Neither a zeroed old reservation nor raised funding can be justified by the amendment.
    for change in ('attempts', 'ceiling'):
        forged = json.loads(current)
        if change == 'attempts':
            forged['attempts'][0]['error_category'] = 'rate_limited'
        else:
            forged['policy']['max_cost_microusd'] += 1
            from edara.llm.budget import policy_sha256
            forged['policy_sha256'] = policy_sha256(forged['policy'])
        (root/'research.json').write_text(json.dumps(forged))
        with pytest.raises((StateStoreError, OSError, ValueError)):
            read_campaign_report(binding)
        (root/'research.json').write_bytes(current)


def test_usd_alias_amendment_preserves_previous_drift_and_limits(tmp_path):
    import hashlib
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.campaign_pricing import amend_usd_response_alias
    from edara.llm.budget import pricing_extends
    from budget_fixture import _policy, BASE_URL, MODEL
    root = tmp_path/'usd'
    binding = create_usd_campaign(root, policy=_policy(max_cost=20000000),
                                  scope_limits_microusd={'local-comparison':100})
    with CampaignLedger(binding, scope_id='prior') as ledger:
        ledger.bind_request('old', 'a'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL,
                                     input_token_upper_bound=50, output_token_limit=10)
        with pytest.raises(LLMBudgetError):
            ledger.reconcile(reservation, response_model='Model-A', prompt_tokens=5,
                             completion_tokens=2, total_tokens=7)
    raw = (root/'research.json').read_bytes()
    previous = json.loads(raw)
    alias = dict(base_url=BASE_URL, model=MODEL, response_model='Model-A')
    args = dict(alias=alias, expected_receipt_sha256=hashlib.sha256(raw).hexdigest(),
                reason='Observed request/response case difference.')
    amendment = amend_usd_response_alias(binding, **args)
    with CampaignLedger(binding, scope_id='new') as ledger:
        current = ledger.receipt()
        assert current['attempts'] == previous['attempts']
        assert current['totals'] == previous['totals']
        assert current['attempts'][0]['status'] == 'billing_uncertain'
        assert current['policy']['max_cost_microusd'] == 20000000
        assert pricing_extends(previous['policy']['pricing'], current['policy']['pricing'])
        ledger.bind_request('new', 'b'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL,
                                     input_token_upper_bound=50, output_token_limit=10)
        ledger.reconcile(reservation, response_model='Model-A', prompt_tokens=5,
                         completion_tokens=2, total_tokens=7)
        assert ledger.attempt_record(reservation)['response_model'] == 'Model-A'
    assert (root/'pricing-amendments'/(amendment['previous_receipt_sha256']+'.receipt.json')).read_bytes() == raw
    current = (root/'research.json').read_bytes()
    args['expected_receipt_sha256'] = hashlib.sha256(current).hexdigest()
    with pytest.raises(StateStoreError, match='new explicit identity'):
        amend_usd_response_alias(binding, **args)
    target = json.loads(current)['policy']['pricing']
    original = previous['policy']['pricing']
    assert not pricing_extends(target, original)
    target[0]['input_microusd_per_million_tokens'] += 1
    assert not pricing_extends(original, target)
    assert (root/'research.json').read_bytes() == current

    forged = json.loads(current)
    forged['pricing_epochs'][0]['policy'] = forged['policy']
    forged['pricing_epochs'][0]['policy_sha256'] = forged['policy_sha256']
    (root/'research.json').write_text(json.dumps(forged))
    from edara.agent.campaign_budget import read_campaign_report
    with pytest.raises((StateStoreError, LLMBudgetError)):
        read_campaign_report(binding)
    (root/'research.json').write_bytes(current)


@pytest.mark.parametrize('repriced', [False, True])
def test_usd_funding_amendment_retains_history_and_reopens(tmp_path, monkeypatch, repriced):
    import hashlib
    from edara.agent.campaign_budget import create_usd_campaign, read_campaign_report
    from edara.agent.campaign_pricing import amend_usd_campaign_funding, amend_usd_response_alias
    from budget_fixture import _policy, BASE_URL, MODEL
    root = tmp_path/'usd-funding'
    binding = create_usd_campaign(root, policy=_policy(max_cost=20000000),
                                  scope_limits_microusd={'local-comparison':100})
    manifest = (root/'campaign.json').read_bytes()
    with CampaignLedger(binding, scope_id='prior') as ledger:
        ledger.bind_request('unknown', 'a'*64)
        call = ledger.reserve(base_url=BASE_URL, model=MODEL,
                              input_token_upper_bound=50, output_token_limit=10)
        ledger.retain_uncertain(call, 'provider_error')
    if repriced:
        raw = (root/'research.json').read_bytes()
        amend_usd_response_alias(binding, alias=dict(base_url=BASE_URL, model=MODEL, response_model='alias'),
            expected_receipt_sha256=hashlib.sha256(raw).hexdigest(), reason='Fixture alias.')
        with CampaignLedger(binding, scope_id='prior') as ledger:
            ledger.bind_request('settled', 'b'*64)
            call = ledger.reserve(base_url=BASE_URL, model=MODEL,
                                  input_token_upper_bound=5, output_token_limit=2)
            ledger.reconcile(call, response_model='alias', prompt_tokens=5, completion_tokens=2, total_tokens=7)
    before = (root/'research.json').read_bytes()
    previous = json.loads(before)
    args = dict(additional_microusd=4000000, expected_receipt_sha256=hashlib.sha256(before).hexdigest(),
                reason='User authorizes four additional USD.')
    import edara.agent.campaign_pricing as implementation
    original_write = implementation.atomic_write_json
    def interrupt(path, value):
        if path == root/'research.json': raise OSError('before atomic funding commit')
        return original_write(path,value)
    monkeypatch.setattr(implementation,'atomic_write_json',interrupt)
    with pytest.raises(OSError,match='atomic funding'):
        amend_usd_campaign_funding(binding,**args)
    assert (root/'research.json').read_bytes()==before
    monkeypatch.setattr(implementation,'atomic_write_json',original_write)
    amendment = amend_usd_campaign_funding(binding,**args)
    current_raw = (root/'research.json').read_bytes()
    current = json.loads(current_raw)
    assert current['attempts']==previous['attempts']
    assert current['totals']==previous['totals']
    assert current['policy']==dict(previous['policy'],max_cost_microusd=24000000)
    assert current['attempts'][0]['status']=='billing_uncertain'
    assert (root/'campaign.json').read_bytes()==manifest
    assert (root/'pricing-amendments'/(args['expected_receipt_sha256']+'.receipt.json')).read_bytes()==before
    assert policy_extends(previous['policy'],current['policy'])
    with CampaignLedger(binding,scope_id='new') as ledger:
        assert ledger.receipt()['attempts']==previous['attempts']
        assert ledger.report()['remaining_microusd']==24000000-previous['totals']['charged_cost_microusd']
    report=read_campaign_report(binding)
    assert report['scope_limits_microusd']=={'local-comparison':100}
    assert amendment['funding']=={'additional_microusd':4000000}
    with pytest.raises(StateStoreError,match='receipt changed'):
        amend_usd_campaign_funding(binding,**args)
    for field in ['attempt','ceiling','price']:
        forged=json.loads(current_raw)
        if field=='attempt':forged['attempts'][0]['error_category']='rate_limited'
        else:
            if field=='ceiling':forged['policy']['max_cost_microusd']+=1
            else:forged['policy']['pricing'][0]['input_microusd_per_million_tokens']+=1
            from edara.llm.budget import policy_sha256
            forged['policy_sha256']=policy_sha256(forged['policy'])
        (root/'research.json').write_text(json.dumps(forged))
        with pytest.raises((StateStoreError,OSError,ValueError,LLMBudgetError)):
            read_campaign_report(binding)
        (root/'research.json').write_bytes(current_raw)


@pytest.mark.parametrize('increase',[0,-1,True,1.5,'4000000'])
def test_usd_funding_rejects_invalid_increase(tmp_path,increase):
    import hashlib
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.campaign_pricing import amend_usd_campaign_funding
    from budget_fixture import _policy
    root=tmp_path/'usd-funding'
    binding=create_usd_campaign(root,policy=_policy(max_cost=20000000),scope_limits_microusd={})
    before=(root/'research.json').read_bytes()
    with pytest.raises(StateStoreError,match='positive integer'):
        amend_usd_campaign_funding(binding,additional_microusd=increase,
            expected_receipt_sha256=hashlib.sha256(before).hexdigest(),reason='Invalid fixture increase.')
    assert (root/'research.json').read_bytes()==before



def test_funded_work_admission_uses_captured_authority(tmp_path,monkeypatch):
    import hashlib
    from copy import deepcopy
    from edara.agent.campaign_budget import create_usd_campaign
    from edara.agent.campaign_pricing import amend_usd_campaign_funding
    from edara.agent import work_continuation as work
    from budget_fixture import _policy
    root=tmp_path/'funded'
    binding=create_usd_campaign(root,policy=_policy(max_cost=20000000),scope_limits_microusd={})
    monkeypatch.setattr(work,'_config',lambda view:dict(campaign=binding))
    old=work.budget_evidence(None)
    amend_usd_campaign_funding(binding,additional_microusd=4000000,
        expected_receipt_sha256=hashlib.sha256((root/'research.json').read_bytes()).hexdigest(),
        reason='Authorized fixture funding.')
    saved=work.budget_evidence(None)
    assert work.check_money(None,saved,23000000)['max_cost_microusd']==24000000
    assert work.check_money(None,old,19000000)['max_cost_microusd']==20000000
    missing=deepcopy(saved);missing.pop('policy_files')
    with pytest.raises(StateStoreError,match='authorization evidence'):
        work.check_money(None,missing,23000000)
    with pytest.raises(StateStoreError,match='exceeds'):
        work.check_money(None,saved,25000000)
    # Captured replay must not read live campaign authority.
    import edara.agent.campaign_budget as campaign
    def no_disk(*args,**kwargs):raise AssertionError('unexpected live authority read')
    monkeypatch.setattr(campaign,'_checked_path',no_disk)
    assert work.check_money(None,saved,23000000)['remaining_microusd']==24000000
