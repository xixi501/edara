"""Offline comparison contracts and real PilotCalls persistence with fake HTTP."""
from copy import deepcopy
import io
import json

import pytest

from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.decisions import SERVICE, MODEL, BASE_URL, service_config
from edara.agent.store_v2 import StateStoreError, digest
from edara.llm.client import LLMClient
from evaluation import policy_context_comparison as comparison
from evaluation.passage_pilot import PilotCalls
from budget_fixture import _policy, BASE_URL as CHAT_URL, MODEL as CHAT_MODEL
from test_agent_decisions import answer


def setup(tmp_path,monkeypatch,*,unknown=False):
    policy=_policy(max_calls=400,max_cost=20_000_000,max_tokens=20_000_000)
    policy['pricing'][0].update(input_microusd_per_million_tokens=42000,output_microusd_per_million_tokens=84000)
    policy['pricing'].append(dict(base_url=BASE_URL,model=MODEL,response_model_aliases=service_config()['response_models'],
        input_microusd_per_million_tokens=42000,output_microusd_per_million_tokens=0,
        source_checked_on='2026-10-09',source_url='https://openrouter.ai/typesafe/jev-1.13'))
    binding=create_usd_campaign(tmp_path/'campaign',policy=policy,scope_limits_microusd={'p222-m2-context':8_000_000})
    setting=dict(base_url=CHAT_URL,api_key_env='POLICY_TEST_KEY',identity=dict(model_id=CHAT_MODEL),
                 parameters=dict(max_tokens=4096,temperature=0,request_options={},response_format_json=True))
    config=dict(campaign=binding,network=dict(mode='strict',proxy=dict(mode='direct')),billing_policy=policy,
        roles=dict(policy=setting,context_judge=setting),decision_services={SERVICE:service_config()})
    value=comparison.suite()
    case=value['cases'][0]
    value['cases']=[case]
    sent=[]
    class Response(io.BytesIO):
        status=200
        def __init__(self,raw):
            super().__init__(raw);self.headers={'Content-Length':str(len(raw))}
    def live(self,request,url,trace):
        trace.begin();trace.finish('success');trace.before_write()
        payload=json.loads(request.data)
        sent.append(payload)
        if unknown:raise TimeoutError('Injected unknown comparison dispatch')
        if 'questions' in payload:return Response(json.dumps(answer(payload)).encode())
        messages=payload['messages']
        body=json.loads(messages[1]['content'])
        if 'rubric' in body:
            result=dict(scores={key:3 for key in body['state']['candidates']})
        else:
            query=body['query']
            meta=query.get('source_context',{})
            available=meta.get('available_sources',[])
            if available:
                result=dict(context_action='read_sources',fragment_ids=[s['fragment_id'] for s in available])
            else:
                result=dict(schema_version='edara.agent-skill-selection/v1',capability_id='literature.search',
                    reason_code='verify_unresolved_route',material_ids=case['oracle']['expected_material_ids'],
                    research_intent=dict(question='Find the missing route validation.',evidence_goals=['Independent evidence'],
                        priorities=['Resolve remaining validation'],strategy='boundary_first',uncertainties=['Validation remains unresolved']))
        return Response(json.dumps(dict(model=CHAT_MODEL,choices=[dict(finish_reason='stop',message=dict(content=json.dumps(result)))],
            usage=dict(prompt_tokens=100,completion_tokens=100,total_tokens=200))).encode())
    monkeypatch.setenv('POLICY_TEST_KEY','fake-only')
    monkeypatch.setenv('JEV','fake-only')
    monkeypatch.setattr(LLMClient,'_open_live',live)
    return value,config,sent


def test_suite_source_isolation_private_oracles_and_native_contracts():
    value=comparison.suite()
    assert len(value['cases'])==18
    assert len(list(comparison.work(value,'all')))==120
    source_families=[]
    for case in value['cases']:
        for row in comparison.source_rows(case):
            source_families.append(row['source_family'])
            assert comparison.exact_read(case,row['descriptor'])==row['text']
        base=comparison.base_capsule(case,{'model_id':'fixture'},optional_target=520)
        managed=comparison.managed_capsule(case,{'model_id':'fixture'})
        assert base['messages'][0]==managed['messages'][0]
        assert comparison.capsule_body(base)['query']['policy_view']==comparison.capsule_body(managed)['query']['policy_view']
        assert set(base['required_ids']) <= {d['memory_id'] for d in managed['fragments']}
        assert 'oracle' not in json.dumps(comparison.judge_payload(case))
        assert 'expected_material_ids' not in json.dumps(managed)
    assert len(source_families)==len(set(source_families))


@pytest.mark.parametrize('field,value',[('end',999999),('start',1),('text_field','/other'),('text_sha256','a'*64)])
def test_exact_source_admission_rejects_tampering(field,value):
    case=comparison.suite()['cases'][0]
    descriptor=deepcopy(comparison.source_rows(case)[2]['descriptor'])
    descriptor[field]=value
    from edara.agent.research_memory import _memory_id
    descriptor['memory_id']=_memory_id(descriptor)
    with pytest.raises(StateStoreError):comparison.exact_read(case,descriptor)


def test_folds_keep_source_occurrences_and_similar_text_remains_distinct():
    cases=comparison.suite()['cases']
    duplicate=cases[0]
    cap=comparison.managed_capsule(duplicate,{'model_id':'fixture'},
        judge_ids=[s['fragment_id'] for s in duplicate['sources']])
    meta=comparison.capsule_body(cap)['query']['source_context']
    assert meta['folded_feedback'][0]['count']==5
    assert len(comparison.source_rows(duplicate))==8
    similar=cases[1]
    cap=comparison.managed_capsule(similar,{'model_id':'fixture'},
        judge_ids=[s['fragment_id'] for s in similar['sources']])
    assert not comparison.capsule_body(cap)['query']['source_context']['folded_feedback']


def test_native_navigation_and_full_readback_capacity():
    case=comparison.suite()['cases'][0]
    identity={'model_id':'fixture'}
    cap=comparison.managed_capsule(case,identity)
    meta=comparison.capsule_body(cap)['query']['source_context']
    ids=[s['fragment_id'] for s in meta['available_sources']]
    action=comparison._next({'paged':False},meta,dict(context_action='read_sources',fragment_ids=ids))
    reread=comparison.managed_capsule(case,identity,read_ids=action[1])
    assert comparison.capsule_body(reread)['query']['source_readback']
    with pytest.raises(ValueError):
        comparison._next({'paged':False},comparison.capsule_body(reread)['query']['source_context'],
            dict(context_action='read_sources',fragment_ids=ids))
    from edara.agent.research_memory import ContextBudgetExceeded
    low=comparison.base_capsule(case,identity)
    low['token_limit']=low['token_count']
    low['capsule_sha256']=digest({k:v for k,v in low.items() if k!='capsule_sha256'})
    with pytest.raises(ContextBudgetExceeded):
        comparison._render(low,comparison.StateRef.parse(case['policy_view']['source_state_ref']),
            comparison.capsule_body(reread)['query'],low['fragments'])


def test_full_fake_four_arm_calls_and_saved_response_recovery(tmp_path,monkeypatch):
    value,config,sent=setup(tmp_path,monkeypatch)
    root=tmp_path/'comparison'
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        report=comparison.run(value,config=config,ledger=ledger,root=root)
        assert report['completed']==4
        assert all(r['task_correct'] for r in report['results'])
        assert any(r['readback_exact'] for r in report['results'])
        assert all(r['http_body_bytes']>0 for r in report['results'])
        assert all(not r['unknown_calls'] for r in report['results'])
        assert len(report['summary']['contrasts'])==3
        count=len(sent)
        cost=ledger.receipt()['totals']['charged_cost_microusd']
        replay=comparison.run(value,config=config,ledger=ledger,root=root)
        assert replay['results']==report['results']
        assert len(sent)==count and ledger.receipt()['totals']['charged_cost_microusd']==cost
        broken=deepcopy(value);broken['cases'][0]['sources'][0]['text']+='changed'
        with pytest.raises(StateStoreError,match='cannot change'):
            comparison.run(broken,config=config,ledger=ledger,root=root)
    comparison.freeze_development(root)
    assert (root/'development-frozen.json').is_file()


def test_received_response_interruption_reuses_delivery(tmp_path,monkeypatch):
    value,config,sent=setup(tmp_path,monkeypatch)
    class Interrupted(PilotCalls):
        def call(self,*args,**kwargs):
            super().call(*args,**kwargs)
            raise SystemExit('after saved delivery')
    root=tmp_path/'comparison'
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        with pytest.raises(SystemExit):
            comparison.run(value,config=config,ledger=ledger,root=root,calls_factory=Interrupted)
    first=deepcopy(sent[0])
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        report=comparison.run(value,config=config,ledger=ledger,root=root)
        assert report['completed']==4
        assert sent.count(first)==1


def test_unknown_outcomes_are_charged_and_never_resent(tmp_path,monkeypatch):
    value,config,sent=setup(tmp_path,monkeypatch,unknown=True)
    root=tmp_path/'comparison'
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        report=comparison.run(value,config=config,ledger=ledger,root=root)
        count=len(sent)
        assert report['completed']==0 and count==4
        assert ledger.receipt()['totals']['charged_cost_microusd']>0
        assert sum(r['cost_microusd'] for r in report['results'])==ledger.receipt()['totals']['charged_cost_microusd']
        assert sum(len(r['unknown_calls']) for r in report['results'])==4
        comparison.run(value,config=config,ledger=ledger,root=root)
        assert len(sent)==count


def test_check_requires_development_freeze_and_budget_preview(tmp_path,monkeypatch):
    value,config,sent=setup(tmp_path,monkeypatch)
    preview=comparison.preview(comparison.suite(),config)
    assert preview['max_calls']==270
    assert preview['complete_reservation_microusd']>0
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        with pytest.raises(StateStoreError,match='Freeze the development'):
            comparison.run(value,config=config,ledger=ledger,root=tmp_path/'comparison',split='check')
    assert not sent


def test_ordinary_scores_require_integers_and_jev_retains_fractional_scores():
    assert comparison.select_scores({'f0':2.5},['f0'])==['f0']
    with pytest.raises(StateStoreError):comparison.select_scores({'f0':2.5},['f0'],integers=True)
    with pytest.raises(StateStoreError):comparison.select_scores({'f0':True},['f0'],integers=True)


@pytest.mark.parametrize('unknown',[False,True])
def test_v2_explicit_json_preserves_v1_and_never_resends_prior_unknown(tmp_path,monkeypatch,unknown):
    value,config,sent=setup(tmp_path,monkeypatch,unknown=unknown)
    root=tmp_path/'v1'
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        before=comparison.run(value,config=config,ledger=ledger,root=root)
        count=len(sent)
        changed=comparison.suite_v2();changed['cases']=value['cases']
        after=comparison.run(changed,config=config,ledger=ledger,root=tmp_path/'v2',replay_from=root)
        assert len(sent)-count==(1 if unknown else 3)
        if unknown:
            assert sum(r['cost_microusd'] for r in after['results'])>0
            assert all(r['status']=='failed' for r in after['results'])
        else:
            assert after['completed']==4
        assert json.loads((root/'suite.json').read_bytes())==value
        new_judges=[body for body in sent[count:] if 'messages' in body and body['messages'][0]['content'].startswith('Score')]
        assert len(new_judges)==1 and 'JSON' in new_judges[0]['messages'][0]['content']


def test_v3_equal_full_capacity_all_arms_without_forced_missing_feedback():
    value=comparison.suite_v3()
    target=comparison._optional_target(value['protocol'])
    assert target is None
    for case in value['cases']:
        base=comparison.base_capsule(case,{'model_id':'fixture'},optional_target=target)
        assert not base['omitted_fragments']
        complete_texts={comparison.exact_read(case,d) for d in base['fragments']}
        for ids in (None,[s['fragment_id'] for s in case['sources']]):
            managed=comparison.managed_capsule(case,{'model_id':'fixture'},judge_ids=ids,optional_target=target)
            assert managed['token_limit']==base['token_limit']==24000
            assert {comparison.exact_read(case,d) for d in managed['fragments']}==complete_texts
            assert comparison.capsule_body(managed)['query']['policy_view']==comparison.capsule_body(base)['query']['policy_view']
    bad=deepcopy(value['protocol']);bad['optional_target']=520
    with pytest.raises(StateStoreError):comparison._optional_target(bad)


def test_v3_real_pilot_fake_calls_have_new_names_and_preserve_legacy(tmp_path,monkeypatch):
    old,config,sent=setup(tmp_path,monkeypatch)
    value=comparison.suite_v3();value['cases']=old['cases']
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        report=comparison.run(value,config=config,ledger=ledger,root=tmp_path/'v3')
        assert report['completed']==4
        assert report['comparison_protocol']['optional_target'] is None
        assert all('-capacity-v3-' in name for row in report['results'] for name in row['calls'])
        base=next(row for row in report['results'] if row['arm']=='baseline')
        assert not base['critical_omissions']
        assert not base['read_ids']
        assert comparison.suite()['protocol']['optional_target']==520
        assert comparison.suite_v2()['protocol']['optional_target']==520
