"""Exact candidate freezing and paid text judging with fixed provider receipts."""
from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.bench import ideabench as ib, ideabench_eval as ev
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest
from tests.framework.test_ideabench import fixture_release
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_max_capacity import maximum_profile


@pytest.fixture
def protocol(tmp_path,monkeypatch):
    sources={'evaluate_hypotheses.py':'f(template="Rating of {hypothesis} against {abstract}")',
        'llm_ranking_eval.py':'prefix = "Rank by {ranking_criteria} in descending order."',
        'analyze_results.py':'raise RuntimeError("must not execute")'}
    hashes={}
    for name,source in sources.items():
        raw=source.encode();(tmp_path/name).write_bytes(raw)
        hashes[name]=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    monkeypatch.setattr(ev,'OFFICIAL_BLOBS',hashes)
    value=ev.load_protocol(tmp_path)
    assert ev.prompts(value,'literal {x}','abstract','gold')['novelty']==(
        'Rank by novelty in descending order.\n\nHypothesis A: \n gold\n\nHypothesis B: \n literal {x}')
    (tmp_path/'analyze_results.py').write_text('altered')
    with pytest.raises(FrameworkError):ev.load_protocol(tmp_path)
    return value


@pytest.mark.parametrize('text,score', [('Rating: 1\nExplanation: Low.',1),
    ('Rating: 7.5/10\nExplanation: Partial.',7.5),('Rating: 10\nExplanation: High.',10),
    ('Rating: 11\nExplanation: Outside.',None),('Rating: 0\nExplanation: Outside.',None),
    ('Rating: 7 or 8\nExplanation: Ambiguous.',None),('Rating: 7',None)])
def test_overlap_bounded_unambiguous_score(text,score):
    parsed=ev.parse_overlap(text)
    assert parsed.get('score')==score
    assert parsed['status']==('invalid' if score is None else 'valid')


@pytest.mark.parametrize('text,score', [('1. Hypothesis A: Better\n2. Hypothesis B: Worse',0),
    ('1. Hypothesis B: Better\n2. Hypothesis A: Worse',1),
    ('Hypothesis A: one\nHypothesis A: two',None),('Hypothesis B: only',None),
    ('Hypothesis A: one\nHypothesis B: two\nHypothesis C: third',None)])
def test_ranking_requires_both_candidates_exactly_once(text,score):
    assert ev.parse_ranking(text).get('score')==score


@pytest.fixture
def bundle(tmp_path,monkeypatch):
    monkeypatch.setattr(ev,'read_release',lambda path:fixture_release()[:3])
    cases,golds,_=ib.build_sample(*fixture_release())
    frozen,exports=tmp_path/'frozen',tmp_path/'exports'
    manifest={'schema_version':ib.BATCH_SCHEMA,'revision':ib.REVISION,'planned_denominator':12,
        'cases':[{'case_id':c['case_id'],'sha256':digest(c)} for c in cases],
        'setting':cases[0]['setting'],'budget_microusd':{'evaluation':12_000_000}}
    ib.publish(frozen/'manifest.json',manifest)
    for index,case in enumerate(cases):
        identity=case['case_id'];qualified=index==0
        ib.publish(frozen/'private'/(identity+'.json'),golds[identity])
        ib.publish(exports/(identity+'.json'),{'schema_version':'ideabench-reviewed-export/v1',
            'case_id':identity,'public_case_sha256':digest(case),'setting':case['setting'],
            'source_revision':'a'*40 if index<2 else 'b'*40,
            'status':'qualified' if qualified else 'missing','hypotheses':['Exact hypothesis'] if qualified else [],
            'plan_version_id':'plan-v2' if qualified else None,'plan_content_hash':'exact-content',
            'lineage':[{'kind':'experiment_plan','version_id':'plan-v2','content_hash':'exact-content',
                'payload':{'hypothesis':' Exact   hypothesis\n'}}],
            'qualification':{'qualification':'eligible','review_completed':True},'executions':[{'status':'completed'}]})
    return ev.freeze_evaluation(frozen,exports,tmp_path/'evaluation',source=tmp_path/'official')


@pytest.mark.parametrize('change',['candidate','active','qualification'])
def test_export_freeze_rejects_rewrite_active_run_or_ineligible_plan(bundle,tmp_path,change):
    path=tmp_path/'exports'/(bundle['cases'][0]['case_id']+'.json')
    value=json.loads(path.read_text())
    if change=='candidate':value['hypotheses']=['Rewritten hypothesis']
    elif change=='active':value['executions'][0]['status']='running'
    else:value['qualification']['qualification']='ineligible'
    path.write_text(json.dumps(value))
    with pytest.raises(FrameworkError):ev.freeze_evaluation(tmp_path/'frozen',tmp_path/'exports',tmp_path/'new-evaluation',source=tmp_path/'official')


def test_all_denominators_missing_and_semantic_reference_remain_frozen(bundle,tmp_path):
    calls=[]
    class Scorer:
        configuration={'fixture':True}
        def score(self,hypothesis,abstract):
            calls.append((hypothesis,abstract))
            return {'bert_score':{'precision':.4,'recall':.5,'f1':.45},'rouge_score':{},'bleu_score':{}}
    output=ev.semantic_scores(bundle,tmp_path/'scores',scorer=Scorer())
    assert len(output['cases'])==12 and len(calls)==1
    assert len(output['source_cohorts']['a'*40])==2 and len(output['source_cohorts']['b'*40])==10
    assert output['aggregate_across_source_versions'] is False
    assert calls[0]==('Exact hypothesis',bundle['cases'][0]['target_abstract'])
    assert bundle['cases'][0]['target_abstract']!=bundle['cases'][0]['reference_hypothesis']
    assert ev.semantic_scores(bundle,tmp_path/'scores',scorer=Scorer())==output and len(calls)==1
    assert ev.metric_summary([.45],12)['missing_or_invalid']==11


@pytest.mark.parametrize('failure',[None,'invalid','unknown','budget'])
@pytest.mark.parametrize('alternate',[False,True])
def test_three_plain_judge_calls_preserve_failures_budget_and_replay(bundle,protocol,tmp_path,monkeypatch,failure,alternate):
    model='alternate-judge' if alternate else 'gpt-4o'
    returned='alternate-judge-snapshot' if alternate else 'gpt-4o-2024-08-06'
    profile=maximum_profile(model=model,text_response_model_aliases=(returned,))
    selection={'alternate_judge_model':model} if alternate else {}
    monkeypatch.setenv(profile.credential_env,'offline-fixture')
    sent=[]
    async def send(prepared,configured):
        sent.append(prepared.body)
        if failure=='unknown':raise FrameworkError('outcome_unknown','Fixture lost response')
        question=prepared.body['messages'][0]['content']
        text=('Rating: 12\nExplanation: Invalid.' if failure=='invalid' else 'Rating: 8\nExplanation: Fixed overlap.') if question.startswith('Rating') else '1. Hypothesis B: Better.\n2. Hypothesis A: Lower.'
        return _raw(prepared,content=text,model=returned)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    root=tmp_path/'judge';cap=1 if failure=='budget' else 1_000_000
    result=ev.judge_case(bundle['cases'][0],protocol,profile,root,budget_microusd=cap,**selection)
    assert len(sent)==(1 if failure=='unknown' else 0 if failure=='budget' else 3)
    assert result['scores']['idea_overlap']['status']==('valid' if failure is None else 'invalid')
    if failure=='invalid':assert result['scores']['novelty']['score']==1
    if failure=='unknown':assert result['budget']['unknown_hold_microusd']>0
    request=json.loads((root/bundle['cases'][0]['case_id']/'request.json').read_text())
    assert ('judge_override' in request)==alternate
    assert ('judge_override' in result)==alternate
    if alternate:assert result['judge_override']=={'model':model,'official_judge':'gpt-4o'}
    if failure is None:
        expected=ev.prompts(protocol,bundle['cases'][0]['hypotheses'][0],
            bundle['cases'][0]['target_abstract'],bundle['cases'][0]['reference_hypothesis'])
        assert [body['messages'] for body in sent]==[[{'role':'user','content':prompt}] for prompt in expected.values()]
        assert all(item['response_model']==returned for item in result['scores'].values())
    count=len(sent)
    monkeypatch.delenv(profile.credential_env)
    assert ev.judge_case(bundle['cases'][0],protocol,profile,root,budget_microusd=cap,**selection)==result
    missing=ev.judge_case(bundle['cases'][1],protocol,profile,root,**selection)
    assert missing['status']=='missing_generation' and len(sent)==count
    assert not (root/bundle['cases'][1]['case_id']/'research.db').exists()


def test_alternate_judge_requires_exact_selection_and_separate_frozen_request(bundle,protocol,tmp_path):
    profile=maximum_profile(model='alternate-judge')
    for selection in (None,'','different-judge'):
        with pytest.raises(FrameworkError):
            ev.judge_case(bundle['cases'][1],protocol,profile,tmp_path/'rejected',alternate_judge_model=selection)
    assert not (tmp_path/'rejected').exists()
    # Even the same profile cannot relabel a saved default evaluation as an override.
    official=maximum_profile(model='gpt-4o')
    result=ev.judge_case(bundle['cases'][1],protocol,official,tmp_path/'frozen')
    with pytest.raises(FrameworkError):
        ev.judge_case(bundle['cases'][1],protocol,official,tmp_path/'frozen',alternate_judge_model='gpt-4o')
    assert ev.judge_case(bundle['cases'][1],protocol,official,tmp_path/'frozen')==result
    with pytest.raises(FrameworkError):
        ev.validate_judge(maximum_profile(model='alternate-judge',parameters={'response_format':{'type':'json_object'}}),
            alternate_judge_model='alternate-judge')


def test_alternate_judge_bundle_freezes_selection_without_generation_calls(bundle,protocol,tmp_path,monkeypatch):
    profile=maximum_profile(model='alternate-judge')
    monkeypatch.setenv(profile.credential_env,'offline-fixture')
    sent=[]
    async def send(prepared,configured):
        sent.append(prepared.body)
        question=prepared.body['messages'][0]['content']
        raw='Rating: 8\nExplanation: Fixture.' if question.startswith('Rating') else '1. Hypothesis B: Better.\n2. Hypothesis A: Lower.'
        return _raw(prepared,content=raw,model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    root=tmp_path/'alternate-batch'
    results=ev.judge_bundle(bundle,protocol,profile,root,alternate_judge_model=profile.model)
    assert len(results)==12 and len(sent)==3
    assert sum(r['status']=='missing_generation' for r in results)==11
    batch=json.loads((root/'batch.json').read_text())
    assert batch['judge_override']=={'model':profile.model,'official_judge':'gpt-4o'}
    assert batch['bundle_sha256']==digest(bundle)
    monkeypatch.delenv(profile.credential_env)
    assert ev.judge_bundle(bundle,protocol,profile,root,alternate_judge_model=profile.model)==results
    assert len(sent)==3


def test_bundle_and_judge_cannot_expand_frozen_protocol(bundle):
    bad=deepcopy(bundle);bad['cases'][0]['hypotheses'].append('Second candidate')
    with pytest.raises(FrameworkError):ev.load_bundle(bad)
    with pytest.raises(FrameworkError):ev.validate_judge(maximum_profile(model='different-judge'))


def test_published_reference_cannot_be_rewritten(bundle,tmp_path):
    path=tmp_path/'frozen/private'/(bundle['cases'][0]['case_id']+'.json')
    value=json.loads(path.read_text());value['abstract_summary']='Regenerated reference answer'
    path.write_text(json.dumps(value))
    with pytest.raises(FrameworkError,match='pinned published release'):
        ev.freeze_evaluation(tmp_path/'frozen',tmp_path/'exports',tmp_path/'changed',source=tmp_path/'official')


def test_missing_judge_credentials_leave_new_batch_unstarted(bundle,protocol,tmp_path,monkeypatch):
    profile=maximum_profile(model='gpt-4o')
    monkeypatch.delenv(profile.credential_env,raising=False)
    root=tmp_path/'unconfigured'
    with pytest.raises(FrameworkError) as error:ev.judge_bundle(bundle,protocol,profile,root)
    assert error.value.code=='credential_missing' and not root.exists()
    with pytest.raises(FrameworkError):ev.judge_case(bundle['cases'][0],protocol,profile,root)
    assert not root.exists()
