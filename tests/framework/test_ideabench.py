"""Synthetic release fixtures and real native boundaries; no external calls."""
from copy import deepcopy
import hashlib
import json

import httpx
import pytest

from edara.framework.bench import ideabench as ib
from edara.framework.bench.ideabench_run import run_case, export_case, case_config, workspace_for, input_constraints, CAP
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import digest
from edara.framework.p1b.models import WorkItem
from edara.framework.scout import boundary
from edara.framework.scout.runner import ScoutRunner
from edara.framework.scout.admission import AdmissionRunner, download_pdf
from tests.framework.test_public_pdf_admission import fixed_http, PDF
from tests.framework.test_policy_offer_integration import BootstrapResponse


def fixture_release(count=14):
    targets, references, domains, decisions = [], {}, {}, {}
    for index in range(count):
        identity = f'target-{index}'
        targets.append({'paperId':identity,'title':f'Private target {index}', 'abstract':f'Private abstract {index}',
            'abstract_summary':f'Private gold {index}', 'year':'2025', 'externalIds':{'DOI':f'10.1000/gold-{index}'}})
        references[identity] = [{'paperId':f'ref-{index}-{n}', 'title':f'Public reference {index}-{n}',
            'abstract':f'The allocation method reserves capacity for infrequent demand under condition {n}. '
                       'The method compares reserve allocation with fixed allocation on matched cases. '
                       'Both conditions receive the same declared resource budget and observation units.',
            'year':'2023','externalIds':{}, 'contexts':'PRIVATE CITING CONTEXT'} for n in range(5)]
        domains[identity] = 'Primary' if index%2 else 'Cross'
        decisions[ib.case_identity(identity)] = {'eligible':True, 'reason':'Reviewed public methodological context.',
            'stratum':'primary' if index%2 else 'cross',
            'references_sha256':digest(ib.sample_references(identity, references[identity]))}
    return targets, references, domains, {'schema_version':'edara.public-context-eligibility/v1',
        'seed':ib.SEED, 'decisions':decisions}


@pytest.fixture
def case():
    return ib.build_sample(*fixture_release())[0][0]


def test_deterministic_stratified_public_intake_has_no_gold_or_citing_context():
    source = fixture_release()
    cases, gold, excluded = ib.build_sample(*source)
    assert len(cases)==12 and len({c['case_id'] for c in cases})==12
    assert [c['case_id'] for c in cases] == [c['case_id'] for c in ib.build_sample(*source)[0]]
    assert sum(gold[c['case_id']]['eligibility']['stratum']=='primary' for c in cases)==6
    for c in cases:
        raw=json.dumps(c)
        assert not any(s in raw for s in ('Private target','Private gold','Private abstract','PRIVATE CITING CONTEXT','target-'))
        assert len(c['references'])==3 and c['source_boundary']['cutoff_date']=='2024-12-31'
        assert ib.load_case(c)==c
    assert not excluded


@pytest.mark.parametrize('mutation', ['gold','topic','context','seed','target'])
def test_public_input_cannot_smuggle_private_material(case, mutation):
    value=deepcopy(case)
    if mutation=='gold':value['abstract_summary']='secret'
    elif mutation=='topic':value['topic']+=' secret target'
    elif mutation=='context':value['references'][0]['contexts']='secret'
    elif mutation=='seed':value['references'][0]['abstract']+=' changed'
    else:value['source_boundary']['forbidden_identity_hashes']=boundary.identity_hashes(value['references'][0])
    with pytest.raises(FrameworkError):ib.load_case(value)


def test_pool_shortfall_transfers_quota_but_never_replaces_failed_cases():
    targets, refs, domains, annotation=fixture_release(16)
    for decision in list(annotation['decisions'].values())[:6]:decision['eligible']=False
    with pytest.raises(FrameworkError, match='Insufficient'):
        ib.build_sample(targets,refs,domains,annotation)
    selected,_,_=ib.build_sample(targets,refs,domains,annotation,count=10)
    assert len(selected)==10
    with pytest.raises(FrameworkError):ib.build_sample(targets,refs,domains,annotation,count=13)


def test_target_aliases_time_and_exact_seed_guard(case,tmp_path):
    rule=case['source_boundary']
    rule={**rule,'forbidden_identity_hashes':boundary.identity_hashes({'title':'Hidden: Target!','doi':'10.1000/hidden','arxiv_id':'2401.12345v1'})}
    for source in ({'title':'hidden target'}, {'url':'https://doi.org/10.1000/hidden'},
                   {'url':'https://arxiv.org/pdf/2401.12345v7.pdf'}):
        assert boundary.rejection(source,rule)=='forbidden_identity'
    assert boundary.rejection({'title':'Allowed','year':'2024'},rule) is None
    assert boundary.rejection({'title':'Allowed','year':'2025'},rule)=='after_cutoff'
    assert boundary.rejection({'title':'Allowed'},rule)=='publication_date_unknown'
    seed=tmp_path/'seed.md';seed.write_text(ib.reference_text(case['references'][0]))
    assert boundary.rejection({'title':'Allowed'},rule,seed_document=seed) is None
    seed.write_text('Other material')
    assert boundary.rejection({'title':'Allowed'},rule,seed_document=seed)=='unbound_seed_document'
    assert boundary.rejection({'source':'uploads','external_id':rule['seed_document_sha256s'][0]},rule,seed_document=seed)=='unbound_seed_document'


def test_filtered_search_and_admission_block_before_model_or_download(case,tmp_path,monkeypatch):
    rule=case['source_boundary']
    rule={**rule,'forbidden_identity_hashes':boundary.identity_hashes({'title':'Hidden target'})}
    ib.publish(tmp_path/boundary.FILE,rule)
    class Search:
        def search(self,*a,**kw):
            works = [WorkItem(source='fixture',external_id=title,title=title,year=year,
                url='https://example.org/'+title,abstract='Abstract '+title) for title,year in
                [('Hidden target','2023'),('Future','2025'),('Allowed','2023')]]
            self.source_results=[{'source':'fixture','status':'done','works':[w.model_dump(mode='json') for w in works]}]
            return works
    scout=ScoutRunner(tmp_path,Search(),mode='fake',max_queries=1)
    try:
        with execution_scope(scout.db,kind='fixture',config={'mode':'fake','literature_boundary':rule},budget_microusd=100):
            result=scout.run('allocation',queries=['allocation'])
            assert result['hits']==1
            rows=scout.db.fetchall('SELECT * FROM scout_hits')
            assert len(rows)==1 and rows[0]['title']=='Allowed'
            raw=' '.join(r[0] or '' for r in scout.db.fetchall('SELECT result FROM jobs'))
            assert 'Abstract Hidden target' not in raw and 'Abstract Future' not in raw
            other=tmp_path/'unbound.md';other.write_text('Unbound source')
            admission=AdmissionRunner(tmp_path)
            try:
                with pytest.raises(FrameworkError,match='unbound_seed_document'):
                    admission.run(rows[0]['hit_id'],document=other,mode='fake')
            finally:admission.close()
    finally:scout.close()


def test_download_redirect_cannot_fetch_target(case,tmp_path,monkeypatch):
    rule={**case['source_boundary'],'forbidden_identity_hashes':boundary.identity_hashes({'arxiv_id':'2401.12345'})}
    def send(request):
        return httpx.Response(302,headers={'location':'https://arxiv.org/pdf/2401.12345v2'})
    _, requests, _=fixed_http(monkeypatch,send)
    with pytest.raises(FrameworkError,match='forbidden_identity'):
        download_pdf('https://papers.example.org/start',tmp_path/'paper.pdf',source_boundary=rule)
    assert len(requests)==1 and not (tmp_path/'paper.pdf').exists()


def test_native_attempt_bootstrap_replay_and_missing_export(case,tmp_path):
    options={'planner_factory':lambda db,b:BootstrapResponse(db),'audit_factory':lambda db,b:BootstrapResponse(db)}
    result=run_case(case,tmp_path/'runs',{},mode='fake',bootstrap_options=options)
    workspace=workspace_for(case,tmp_path/'runs')
    assert workspace.is_dir()
    # Fake default deliberately stops; an unfinished run never becomes an external hypothesis.
    exported=export_case(case,tmp_path/'runs',tmp_path/'export')
    assert exported['status']=='missing' and exported['hypotheses']==[]
    assert exported['budget']['limit_microusd']==CAP
    with pytest.raises(FrameworkError,match='frozen attempt'):
        run_case(case,tmp_path/'runs',{},mode='fake',bootstrap_options=options)
    with pytest.raises(FrameworkError,match='cannot be replaced'):
        run_case(case,tmp_path/'runs',{'source_revision':'changed'},mode='fake',resume=True,bootstrap_options=options)
    assert export_case(case,tmp_path/'runs',tmp_path/'export')==exported


def test_frozen_pilot_cannot_expand_scope_or_per_case_budget(case):
    for config in ({'budget_microusd':CAP+1}, {'budget_microusd':0}, {'budget_microusd':True},
                   {'authorization_scope':'research_preparation'}, {'final_plan_review_required':False},
                   {'research_tree':[]}, {'research_tree':{'completion_target':[]}},
                   {'policy_guidance_version':'unreviewed'}, {'rubric_policy':'stage-rubrics/v1'}):
        with pytest.raises(FrameworkError):case_config(case,config,mode='live')


def test_partial_freeze_is_rejected_before_bootstrap_or_calls(case,tmp_path):
    from edara.framework.policy.runtime import freeze_runtime_config
    partial = freeze_runtime_config({'mode':'fake'})
    assert 'atom_evidence_limits' not in partial
    with pytest.raises(FrameworkError, match='partially frozen'):
        run_case(case,tmp_path/'runs',partial,mode='fake')
    assert not (tmp_path/'runs').exists()


def test_input_clarification_is_explicit_and_does_not_change_source_boundary(case):
    old = case_config(case, {}, mode='live')
    new = case_config(case, {'benchmark_input_guidance_version':'public-supplement/v1'}, mode='live')
    assert 'benchmark_input_guidance_version' not in old
    assert old['literature_boundary'] == new['literature_boundary'] == case['source_boundary']
    assert input_constraints(old)[-1] == 'Supplementary literature must satisfy the frozen source boundary; supplied excerpts are abstracts only.'
    assert input_constraints(new)[:2] == input_constraints(old)[:2]
    assert 'available full text' in input_constraints(new)[-1]
    with pytest.raises(FrameworkError):
        case_config(case, {'benchmark_input_guidance_version':'unrestricted'}, mode='live')


@pytest.mark.parametrize('pilot_config', [{}, {'policy_guidance_version':'goal-context/v2',
    'rubric_policy':'stage-rubrics/v3','benchmark_input_guidance_version':'public-supplement/v1'},
    {'policy_guidance_version':'goal-context/v3', 'rubric_policy':'stage-rubrics/v4',
     'benchmark_input_guidance_version':'public-supplement/v1', 'scope_guidance_version':'scope-calibration/v1',
     'benchmark_output_guidance_version':'concise-hypothesis/v1'},
    {'policy_guidance_version':'goal-context/v4', 'rubric_policy':'stage-rubrics/v4',
     'benchmark_input_guidance_version':'public-supplement/v1', 'scope_guidance_version':'scope-calibration/v2',
     'benchmark_output_guidance_version':'concise-hypothesis/v1'},
    {'policy_guidance_version':'goal-context/v2', 'rubric_policy':'stage-rubrics/v4',
     'benchmark_input_guidance_version':'public-supplement/v1', 'scope_guidance_version':'scope-calibration/v2',
     'benchmark_output_guidance_version':'concise-hypothesis/v1'},
    {'policy_guidance_version':'goal-context/v2', 'rubric_policy':'stage-rubrics/v5',
     'benchmark_input_guidance_version':'public-supplement/v1', 'scope_guidance_version':'scope-calibration/v2',
     'benchmark_output_guidance_version':'concise-hypothesis/v1'},
    pytest.param({'idea_portfolio':{'protocol':'candidate-comparison/v2'},
        'research_tree':{'protocol':'priority-dfs/v1','completion_target':'plan_delivered'},
        'plan_closeout_policy':'budget-reserve/v1'}, id='native-reserve-closeout'),
    *[pytest.param({'idea_portfolio':{'protocol':'candidate-comparison/v2'},
        'research_tree':{'protocol':'priority-dfs/v1','completion_target':goal}}, id='native-comparison-'+goal)
      for goal in ('plan_reviewed','plan_delivered')],
    pytest.param({'policy_guidance_version':'goal-context/v5', 'rubric_policy':'stage-rubrics/v6',
     'benchmark_input_guidance_version':'public-supplement/v2', 'scope_guidance_version':'scope-calibration/v2',
     'benchmark_output_guidance_version':'concise-hypothesis/v1'}, id='integrity-v6')])
def test_native_topic_to_plan_and_exact_export_with_fixed_provider(case,tmp_path,pilot_config,monkeypatch):
    from edara.framework.p1a.db import Database
    from edara.framework.policy.offers import OfferSelection
    from edara.framework.policy.runtime import Runtime
    from edara.framework.research.fake import fake_reviewers, FakeStageClient
    from tests.framework.test_candidate_comparison_workflow import ComparisonPolicy as PlanWorkflowPolicy
    from tests.framework.test_policy_offer_integration import ContrastAuthor, EvidenceResponse
    from tests.framework.test_policy_research_loop import TracingDispatcher, decision_for, selection_for
    from tests.framework.test_policy_experiments import PlanAuthor
    trace=[]
    instances=[]
    class EmptySearch:
        def search(self,*a,**kw):return []
    class Selector(PlanWorkflowPolicy):
        def select(self,offers,observation,**kwargs):
            assert len(self.selections)<40, self.selections[-2:]
            enabled=[o for o in offers if o['enabled']]
            search=observation['search_obligations']
            if not search['topic_search']['completed']:
                offer=next(o for o in enabled if o['action']=='seek_evidence' and o['operation']!='atom_evidence')
                task={'problem_refs':[k for k,v in offer['catalog'].items() if v['kind']=='problem'],'queries':['initial topic query'],'max_results':2,
                      'approach':'Search for related source material.','expected_information':'A real fixed-response search receipt.'}
            elif not observation['evidence']:
                document=next(d for d in observation['staged_documents'] if not d.get('processed'))
                selected=selection_for(offers,decision_for(observation,'admit_evidence',
                    problem_ids=[p['problem_id'] for p in observation['problems'] if p.get('family_id')=='topic'],
                    parameters={'source':'uploads','document_sha256':document['document_sha256']}))
                self.selections.append(selected.model_dump(mode='json'))
                return selected
            elif observation['research_tree']['active_version_ids'] and search['atoms']['pending']:
                offer=next(o for o in enabled if o['operation']=='atom_evidence_batch')
                pending={a['atom_id'] for a in search['atoms']['targets'] if a['blocking_reasons']}
                target=next(t for t in offer['parameters']['targets'] if t['atom_id'] in pending)
                alias=next(k for k,v in offer['catalog'].items() if v['id']==target['atom_id'])
                task={'members':[{'target_ref':alias,'problem_refs':[],'queries':['dependency query'],'max_results':2,
                    'requested_need':'support','search_scope':'The measured source mechanism and boundary',
                    'approach':'Search for supporting and conflicting observations.','expected_information':'Preserve an empty search and unresolved external support.'}]}
            else:
                selected=super().select(offers,observation,**kwargs)
                offer=next(o for o in offers if o['offer_id']==selected.offer_id)
                if offer['action']=='conclude' and offer['operation'] != 'plan_delivered':
                    aliases={v['id']:k for k,v in offer['catalog'].items() if v['kind']=='search'}
                    selected=selected.model_copy(update={'research_task':{**selected.research_task,'search_dispositions':[
                        {'search_refs':[aliases[s['job_id']]],'outcome':'deferred','source_refs':[],
                         'reason':'The fixed search returned no new evidence; this is an engineering fixture only.'}
                        for s in observation['run_requirements']['searches']]}})
                return selected
            selected=OfferSelection(offer_id=offer['offer_id'],reason='Complete the exact current source obligation.',research_task=task)
            self.selections.append(selected.model_dump(mode='json'))
            return selected
    def factory(workspace,config):
        db=Database(workspace/'research.db')
        policy=Selector(trace=trace,case_id=case['case_id'])
        if config.get('plan_closeout_policy'):
            from edara.framework.research.service import ResearchService
            monkeypatch.setattr('edara.framework.policy.budget_stage.closing_reserve',
                lambda budget: budget['limit_microusd'] if ResearchService(db.conn).current_selection() else 0)
        author=ContrastAuthor(db)
        from edara.framework.research.idea_portfolio import FakeIdeaPortfolioClient
        dispatcher=TracingDispatcher(workspace,mode='fake',scout_search=EmptySearch(),
            portfolio_reviewer=FakeIdeaPortfolioClient(db) if config.get('idea_portfolio') else None,
            portfolio_reviewer_descriptor={'reviewer_id':'fixture-comparator','model_family':'independent','config_hash':'fixture'} if config.get('idea_portfolio') else None,
            p2_clients={'idea':author,'method':author,'cross':author,'critic':FakeStageClient(db)},p3_editor=author,evidence_assessor=EvidenceResponse(db),
            reviewers=fake_reviewers(db),experiment_clients={'experiment_plan':PlanAuthor(db)})
        instances.append(policy)
        return Runtime(policy,policy,dispatcher,memory=db,config=config)
    options={'planner_factory':lambda db,b:BootstrapResponse(db),'audit_factory':lambda db,b:BootstrapResponse(db)}
    result=run_case(case,tmp_path/'runs',pilot_config,mode='fake',bootstrap_options=options,runtime_factory=factory)
    goal = pilot_config.get('research_tree', {}).get('completion_target', 'plan_reviewed')
    assert result['status']==goal,result
    if pilot_config.get('idea_portfolio'):
        observations = instances[0].observations
        ready = [v for v in observations if (v.get('idea_portfolio') or {}).get('comparison_ready')]
        assert ready, 'Actual native round must reach two-candidate comparison'
        assert all('compare_candidates' in v['mandate']['allowed_actions'] for v in ready)
        from edara.framework.policy.delivery import load
        proof = load(result['workspace'])
        assert proof['candidate_comparison']['records']
        from edara.framework.research.service import ResearchService
        verification = Database(result['workspace']+'/research.db')
        try:
            from edara.framework.policy import research_tree
            state = research_tree.view(verification.conn)
            assert ResearchService(verification.conn).eligibility(state['final_version_id'])['review_completed']
            if pilot_config.get('plan_closeout_policy'):
                assert state['delivery']['trigger'] == 'budget_reserve'
        finally:
            verification.close()
    if pilot_config.get('rubric_policy') == 'stage-rubrics/v6':
        from pathlib import Path
        import sqlite3
        from edara.framework.design.stage_rubrics_v6 import AUTHOR_GUIDANCE
        from edara.framework.policy.materials import staged_documents
        with sqlite3.connect(Path(result['workspace'])/'research.db') as conn:
            assert [item['title'] for item in staged_documents(conn)] == [ref['title'] for ref in case['references']]
            author_stages = set()
            for (raw,) in conn.execute('SELECT request_json FROM calls'):
                packet = json.loads(raw).get('user', {})
                packet = json.loads(packet) if isinstance(packet, str) else packet
                rubric = packet.get('authoring_rubrics') if isinstance(packet, dict) else None
                if rubric and rubric.get('protocol') == 'stage-rubrics/v6':
                    stage = rubric['stage']
                    assert AUTHOR_GUIDANCE[stage] in packet['authoring_guidance']
                    author_stages.add(stage)
            assert author_stages == {'idea', 'method', 'proposal', 'experiment_plan'}
    exported=export_case(case,tmp_path/'runs',tmp_path/'export')
    if goal == 'plan_delivered':
        assert exported['status'] == 'missing'  # Official benchmark export still requires strict eligible terminal.
        return
    assert exported['status']=='qualified' and len(exported['hypotheses'])==1
    plan=next(v for v in exported['lineage'] if v['kind']=='experiment_plan')
    assert exported['hypotheses']==[' '.join(plan['payload']['hypothesis'].split())]
    assert {'idea','method','proposal','experiment_plan'} <= {v['kind'] for v in exported['lineage']}
    assert exported['qualification']['required_reviewers']==1
    replay=run_case(case,tmp_path/'runs',pilot_config,mode='fake',resume=True,bootstrap_options=options,runtime_factory=factory)
    assert replay['replayed']
    assert export_case(case,tmp_path/'runs',tmp_path/'export')==exported


def test_complete_frozen_case_retains_search_and_reduced_budget(case,tmp_path):
    config = case_config(case, {'budget_microusd':CAP-250_000,
        'policy_guidance_version':'goal-context/v2','rubric_policy':'stage-rubrics/v4',
        'scope_guidance_version':'scope-calibration/v2',
        'benchmark_output_guidance_version':'concise-hypothesis/v1'}, mode='fake')
    assert config['atom_evidence_limits'] and config['runtime_config_schema']=='execution-config/v1'
    test_native_topic_to_plan_and_exact_export_with_fixed_provider(case,tmp_path,config)
    exported=json.loads((tmp_path/'export'/(case['case_id']+'.json')).read_text())
    assert exported['budget']['limit_microusd']==CAP-250_000


def test_case_config_accepts_scope_calibration_v3(case):
    config = case_config(case, {"scope_guidance_version": "scope-calibration/v3"}, mode="fake")
    assert config["scope_guidance_version"] == "scope-calibration/v3"


def test_existing_frozen_attempt_retains_its_original_final_review_contract(case):
    current = case_config(case, {}, mode='fake')
    assert current['final_plan_review_required'] is True
    historical = {k:v for k,v in current.items() if k != 'final_plan_review_required'}
    assert case_config(case, historical, mode='fake') == historical
