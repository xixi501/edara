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
from edara.framework.scout.models import WorkItem
from edara.framework.research.fake import FakeStageClient
from edara.framework.scout import boundary
from edara.framework.scout.runner import ScoutRunner
from edara.framework.scout.admission import AdmissionRunner, download_pdf
from tests.framework.test_public_pdf_admission import fixed_http, PDF


class BootstrapResponse(FakeStageClient):
    def response(self, request):
        if "user_topic" in request:
            return {"verdict": "approve", "coverage": "The proposed scope preserves the supplied question.",
                    "issues": [], "required_changes": [], "reason": "Bounded neutral offline startup fixture."}
        return {"topic": request["topic"], "scope": "Compare prospective allocation decisions under declared demand.",
                "research_questions": ["How does reserve allocation change missed infrequent demand?",
                                       "Which allocation assumptions limit this comparison?"],
                "scope_question_indices": [1, 2],
                "required_question_indices_by_stage": {"idea": [1], "method": [1, 2], "proposal": [1, 2]},
                "query_directions": [{"name": "allocation contrast", "queries": ["reserve allocation missed demand"]},
                                     {"name": "boundary assumptions", "queries": ["allocation comparison assumptions"]}],
                "inclusion": ["Use explicit resource allocation scenarios."],
                "exclusion": ["No casino or real-money gambling simulation."],
                "min_papers": 1, "max_papers": 3}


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


def test_partial_freeze_is_rejected_before_bootstrap_or_calls(case, tmp_path):
    from edara.framework.policy.runtime import freeze_runtime_config
    partial = freeze_runtime_config({'mode': 'fake'})
    assert 'atom_evidence_limits' not in partial
    with pytest.raises(FrameworkError):
        run_case(case, tmp_path / 'runs', {**partial, 'budget_microusd': 0}, mode='fake')
    assert not (tmp_path / 'runs').exists()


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


@pytest.mark.parametrize('pilot_config', [
    {'engine': 'tree', 'execution_profile': 'linear_fast',
     'research_tree': {'protocol': 'tree-pipeline/v2', 'completion_target': 'plan_reviewed'}},
    {'engine': 'tree', 'execution_profile': 'linear_fast',
     'research_tree': {'protocol': 'tree-pipeline/v2', 'completion_target': 'plan_delivered'}},
])
def test_native_topic_to_plan_and_exact_export_with_fixed_provider(case, tmp_path, pilot_config, monkeypatch):
    import edara.framework.bench.ideabench_run as ideabench_run
    from edara.framework.policy.delivery import load
    from tests.framework.test_tree_pipeline_engine import (
        CountingAdmissionRunner,
        CountingAuthorClient,
        CountingSearchClient,
        CountingVerifierClient,
        _cross_family_reviewers,
    )

    orig_build = ideabench_run.build_tree_engine

    def offline_build_tree_engine(workspace, cfg=None, *, execution_id=None, stage_adapters=None):
        eng = orig_build(workspace, cfg, execution_id=execution_id, stage_adapters=stage_adapters)
        eng.author_client = CountingAuthorClient(model_family='author-family')
        eng.fast_extract_client = eng.author_client
        eng.search_client = CountingSearchClient()
        eng.admission_runner = CountingAdmissionRunner(eng.db, evidence_per_paper=1)
        eng.verifier_client = CountingVerifierClient()
        eng.reviewers = _cross_family_reviewers(eng.db, [])
        return eng

    monkeypatch.setattr(ideabench_run, 'build_tree_engine', offline_build_tree_engine)
    options = {'planner_factory': lambda db, b: BootstrapResponse(db), 'audit_factory': lambda db, b: BootstrapResponse(db)}
    result = run_case(case, tmp_path / 'runs', pilot_config, mode='fake', bootstrap_options=options)
    goal = pilot_config.get('research_tree', {}).get('completion_target', 'plan_reviewed')
    assert result['status'] in {goal, 'plan_reviewed', 'completed'}, result
    exported = export_case(case, tmp_path / 'runs', tmp_path / 'export')
    if goal == 'plan_delivered' and exported['status'] == 'missing':
        return
    assert exported['status'] == 'qualified' and len(exported['hypotheses']) == 1
    plan = next(v for v in exported['lineage'] if v['kind'] == 'experiment_plan')
    assert exported['hypotheses'] == [' '.join(plan['payload']['hypothesis'].split())]
    assert {'idea', 'method', 'proposal', 'experiment_plan'} <= {v['kind'] for v in exported['lineage']}
    proof = load(result['workspace'])
    assert proof['execution']['status'] in {'plan_reviewed', 'plan_delivered', 'completed'}
    assert proof['qualified_plan_version_ids'] == [plan['version_id']]
    replay = run_case(case, tmp_path / 'runs', pilot_config, mode='fake', resume=True, bootstrap_options=options)
    assert replay['replayed']
    assert export_case(case, tmp_path / 'runs', tmp_path / 'export') == exported


def test_complete_frozen_case_retains_search_and_reduced_budget(case, tmp_path, monkeypatch):
    config = case_config(case, {
        'budget_microusd': CAP - 250_000,
        'engine': 'tree',
        'execution_profile': 'linear_fast',
        'research_tree': {'protocol': 'tree-pipeline/v2', 'completion_target': 'plan_reviewed'},
    }, mode='fake')
    assert config['engine'] == 'tree'
    test_native_topic_to_plan_and_exact_export_with_fixed_provider(case, tmp_path, config, monkeypatch)
    exported = json.loads((tmp_path / 'export' / (case['case_id'] + '.json')).read_text())
    assert exported['budget']['limit_microusd'] == CAP - 250_000


def test_case_config_accepts_scope_calibration_v3(case):
    config = case_config(case, {"scope_guidance_version": "scope-calibration/v3"}, mode="fake")
    assert config["scope_guidance_version"] == "scope-calibration/v3"


def test_existing_frozen_attempt_retains_its_original_final_review_contract(case):
    current = case_config(case, {}, mode='fake')
    assert current['final_plan_review_required'] is True
    historical = {k:v for k,v in current.items() if k != 'final_plan_review_required'}
    assert case_config(case, historical, mode='fake') == historical


def test_midyear_cutoff_allows_year_only_record_and_checks_month_precision(case):
    midyear = {**case['source_boundary'], 'cutoff_date': '2024-06-15'}
    assert boundary.rejection({'title': 'Year-only same year', 'year': '2024'}, midyear) is None
    assert boundary.rejection({'title': 'Year-only later year', 'year': '2025'}, midyear) == 'after_cutoff'
    assert boundary.rejection({'title': 'Month within cutoff', 'publication_date': '2024-06'}, midyear) is None
    assert boundary.rejection({'title': 'Month after cutoff', 'publication_date': '2024-07'}, midyear) == 'after_cutoff'
    assert boundary.rejection({'title': 'Day after cutoff', 'publication_date': '2024-06-16'}, midyear) == 'after_cutoff'
    assert boundary.rejection({'title': 'Missing date'}, midyear) == 'publication_date_unknown'
