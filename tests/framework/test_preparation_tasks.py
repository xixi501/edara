"""Stable task, immutable draft and deterministic syntax failure trajectories."""
from copy import deepcopy
import json
import pytest
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import parse_and_validate, validate_preparation_output
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.tasks import ensure, get, transition
from edara.framework.experiments.drafts import DraftService
from edara.framework.experiments.preparation import PreparationStepV3
from edara.framework.experiments.preparation_tools import tool_schemas
from tests.framework.test_research_versions import research
from tests.framework.test_preparation_loop import prepare_authority, config
from tests.framework.test_experiment_effects import job


@pytest.mark.parametrize('content', ['```json\n{"a": 1}\n```', '```\n{"a": [1, 2]}\n```', '{"a": {"b": 2}}'])
def test_parse_and_validate_strips_markdown_fence_without_mutating_values(content):
    value = parse_and_validate(content, lambda d: d)
    assert isinstance(value, dict) and 'a' in value


@pytest.mark.parametrize('content', ['{"a":1} {}', '{"a":1} text', '{"a":1}}}', '{"a":"unfinished', '{"a":1,"a":2}}'])
def test_malformed_json_is_blocked_without_multipass_syntax_guessing(content):
    with pytest.raises(FrameworkError) as err:
        parse_and_validate(content, lambda d: d)
    assert err.value.code == 'output_contract_blocked'
    assert err.value.diagnostics['classification'] == 'schema'

def test_task_reference_does_not_reparent_or_reset_scope_and_draft_replay_is_exact(research):
    db,_,_=research;service,plan,mandate=prepare_authority(research)
    with execution_scope(db,kind='experiment',config=config(),budget_microusd=100000) as e:
        first=job(db,'first-delegation');second=job(db,'second-delegation')
        request={'job_id':first,'plan_version_id':plan['version_id'],'mandate_version':mandate['mandate_version']}
        task=ensure(db.conn,request);before=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task,)))
        assert ensure(db.conn,{**request,'job_id':second})==task
        after=dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(task,)))
        assert before==after and after['parent_job_id']==e['execution_id']
        scopes=[dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')]
        with job_scope(db,task,reference_existing=True):
            writer=job(db,'writer');writer2=job(db,'writer2')
            d=DraftService(service,task,plan['version_id'])
            with job_scope(db,writer):
                a=d.put(writer,'main.py','print(1)\n',None)
                assert d.put(writer,'main.py','print(1)\n',None)==a # Lost caller receipt.
                with pytest.raises(FrameworkError):d.put(writer,'main.py','print(2)',None)
            with job_scope(db,writer2):
                with pytest.raises(FrameworkError):d.put(writer2,'main.py','print(2)',None)
                b=d.put(writer2,'main.py','print(2)\n',a['file_version'])
                assert d.read(a['file_version'])['text']=='print(1)\n'
                assert d.read(b['file_version'])['text']=='print(2)\n'
                for path in ['../bad','/root.py','C:/bad.py','a\\b.py','a//b.py']:
                    with pytest.raises(FrameworkError):d.put(writer2,path,'x',None)
                with pytest.raises(FrameworkError):DraftService(service,'another-task',plan['version_id']).read(a['file_version'])
                assert service.conn.execute('SELECT COUNT(*) FROM experiment_resources').fetchone()[0]==2
        assert RuntimeService(db.conn).budget('run:'+e['execution_id'])['limit_microusd']==100000
        assert all(s in [dict(r) for r in db.fetchall('SELECT * FROM execution_scopes')] for s in scopes)
        transition(db.conn,task,'running')
        RuntimeService(db.conn).finish(e['execution_id'],'waiting',result={'status':'dispatch_failed','error':'Fixed framework failure'})
        from edara.framework.experiments.tasks import active_view
        projected=next(t for t in active_view(db.conn) if t['task_id']==task)
        assert projected['effective_state']=='waiting' and projected['wait_reason']=='technical'

def test_new_stage_contract_advertises_manifest_not_analysis_copy():
    from edara.framework.experiments.drafts import TOOLS
    p={'protocol':'experiment-preparation/v1','task_runtime':'preparation-task/v2','responsibility_policy':'system-preparation/v1',
       'plan_version_id':'plan','plan':{'protocol':[]},'tool_schemas':tool_schemas()|{k:v.model_json_schema() for k,v in TOOLS.items()}}
    schema=PreparationStepV3.model_json_schema()['$defs']['ImplementationSubmission']['properties']
    assert 'manifest_id' in schema and 'files' not in schema and 'analysis_definition' not in schema
    assert validate_preparation_output({'action':'put_draft_file','reason':'Save generated code','parameters':{'path':'a.py','content':'pass','expected_version':None}},p)['action']=='put_draft_file'

def test_serial_task_ownership_reuses_existing_task_without_duplicates(research):
    db, _, _ = research
    _, plan, mandate = prepare_authority(research)
    with execution_scope(db, kind='experiment', config=config(), budget_microusd=100000):
        req = {'job_id': job(db, 'j1'), 'plan_version_id': plan['version_id'], 'mandate_version': mandate['mandate_version']}
        t1 = ensure(db.conn, req)
        t2 = ensure(db.conn, {**req, 'job_id': job(db, 'j2')})
        assert t1 == t2
        assert len(db.fetchall("SELECT job_id FROM jobs WHERE kind='experiment_preparation'")) == 1


def test_correction_count_survives_file_edits_and_changed_error_names():
    from edara.framework.experiments.preparation import correction_failures
    history=[]
    for number in range(3):
        history.extend([{'action':'run_preflight','outcome':{'status':'failed','code':'changed-'+str(number)}},
                        {'action':'put_draft_file','outcome':{'file_version':str(number)}}])
    assert len(correction_failures(history))==3
    history.append({'action':'needs_design','outcome':{'status':'needs_design'}})
    assert len(correction_failures(history))==3
    history.append({'action':'submit_implementation','decision':{'implementation':{'analysis_definition':{'estimand':'proposed'}}},'outcome':{'status':'failed'}})
    assert len(correction_failures(history))==3
    history.append({'action':'run_preflight','outcome':{'status':'succeeded'}})
    assert correction_failures(history)==[]


def test_saved_drafts_recover_separately_without_model_repurchase(research, monkeypatch):
    from tests.framework.test_execution_operations import _raw
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.experiment_fixture import implementation, make_version
    from tests.framework.test_research_versions import idea_request, promotion
    from edara.framework.experiments.service import ExperimentService
    from edara.framework.experiments.preparation import PreparationStepV2
    from edara.framework.experiments.tasks import candidate_outputs, recover_candidates
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.experiments import store as exp_store
    from edara.framework.policy.science import PolicyScienceService
    from edara.framework.policy.science_models import MandatePolicy
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.research.models import ExecutionContext, ReviewRequest
    from edara.framework.research.reviews import Reviewer, run_bundle, _profile_identity

    db, svc, contract = research
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    sent = []
    outputs = []

    async def send(prepared, profile):
        user_text = prepared.body['messages'][-1]['content']
        if 'responsibility_policy' not in user_text:
            content = json.dumps(FakeStageClient(db).response(json.loads(user_text)))
            return _raw(prepared, content=content, model=profile.model)
        sent.append(prepared)
        return _raw(prepared, content=outputs[len(sent) - 1], model=profile.model)

    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)

    def _live_approve(version, key):
        reviewers = []
        for i in range(3):
            prof = _profile().model_copy(update={'model': f'deepseek-flash-{i}', 'model_family': f'family-{i}'})
            config_hash, _ = _profile_identity(prof.model_dump(mode='json'))
            reviewers.append(Reviewer(
                reviewer_id=f'r{i}',
                model_family=f'family-{i}',
                config_hash=config_hash,
                client=LiveModelClient(db, prof, budget_microusd=100_000),
            ))
        rev_policy = svc.review_policy(
            version['version_id'],
            reviewers=[r.descriptor() for r in reviewers],
            author_model_family='author-fixture',
        )
        bundle = svc.prepare_review(
            ReviewRequest(
                version_id=version['version_id'],
                expected_head=version['version_id'],
                expected_topic_contract_version=version['topic_contract_version'],
                idempotency_key=f'live-review-{key}',
                mode='live',
                budget_microusd=100_000,
                execution_context=ExecutionContext(source='test', actor='operator'),
            ),
            rev_policy,
        )
        with execution_scope(db, kind='review', config={'mode': 'live'}, budget_microusd=100_000):
            run_bundle(db, bundle['bundle_id'], reviewers)
        assert svc.eligibility(version['version_id'])['qualification'] == 'eligible'

    idea = svc.create_version(idea_request(contract))
    _live_approve(idea, 'idea')
    svc.promote(promotion(svc, idea))
    method = make_version(svc, contract, 'method', {
        'title': 'Measure the contrast', 'steps': ['Measure each independent unit.'],
        'validation': ['Compare the prespecified unit-level measurements.'], 'required_evidence': ['e1'],
    }, [idea['version_id']])
    _live_approve(method, 'method')
    proposal = make_version(svc, contract, 'proposal', {
        'title': 'A bounded measurement study', 'problem': 'The contrast is not measured.',
        'gap': 'The empirical difference is unknown.', 'idea': 'Measure a bounded contrast prospectively.',
        'method': ['Measure independent units.'], 'validation': ['Report all declared observations.'],
        'rq_coverage': {'rq-1': 'direct'},
    }, [method['version_id']])
    _live_approve(proposal, 'proposal')
    science = PolicyScienceService(db.conn)
    science.initialize()
    original = science.ensure_mandate(contract['version_id'])
    service = ExperimentService(db.conn)
    service.initialize()
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as local:
        exec_mandate = service.authorize({
            'job_id': local['execution_id'],
            'expected_mandate_version': original['mandate_version'],
            'idempotency_key': 'authorize-plan-creation',
            'reason': 'Authorize plan creation before narrowing to preparation',
        })['mandate']
    plan = make_version(svc, contract, 'experiment_plan', {
        'proposal_version_id': proposal['version_id'], 'mandate_version': exec_mandate['mandate_version'], 'rq_ids': ['rq-1'],
        'purpose': 'exploratory', 'objective': 'Measure the contrast', 'hypothesis': 'The contrast changes measurements',
        'conditions': ['observed'], 'falsification': 'Measurements fail to show a difference',
        'independent_unit': 'case_id', 'sampling_plan': 'Use all fixed independent cases once',
        'sample_size_rationale': 'Feasibility observation; no population claim', 'units': ['u1', 'u2'],
        'randomization': 'Fixed order without randomized causal inference',
        'protocol': [{'node_id': 'measure', 'kind': 'compute', 'purpose': 'Read independent measurements'}],
        'analysis': {'estimand': 'Mean observed measurement', 'metrics': ['measurement'], 'independent_unit': 'case_id',
                     'aggregation': 'Mean over independent cases', 'missing_rule': 'error',
                     'uncertainty_method': 'Descriptive only; no population inference',
                     'interpretation_rules': ['Report observations without claiming hypothesis confirmation']},
        'resource_requirements': {'cpu': True}, 'stop_conditions': ['Stop at declared resource bounds'],
        'decision_rules': ['Use the findings to decide whether a stronger design is needed'],
    }, [proposal['version_id']])
    _live_approve(plan, 'plan')
    narrow = MandatePolicy.model_validate(
        {k: exec_mandate[k] for k in MandatePolicy.model_fields if k in exec_mandate}
    ).model_dump(mode='json')
    narrow['allowed_actions'] = ['inspect', 'author_artifact', 'review_version', 'conclude', 'request_user_input']
    with exp_store.transaction(db.conn):
        prep_seed = science._save_mandate({**narrow, 'topic_contract_version': contract['version_id']}, exec_mandate['mandate_version'])
    with execution_scope(db, kind='experiment_authorize', source='human', config={'mode': 'local'}) as local:
        mandate = service.authorize({
            'job_id': local['execution_id'],
            'scope': 'preparation',
            'expected_plan_version': plan['version_id'],
            'expected_mandate_version': prep_seed['mandate_version'],
            'idempotency_key': 'prepare-authority-draft-recovery',
            'reason': 'Authorize preparation without subjects',
        })['mandate']
    cfg = config(); cfg.update(mode='live', implementation_model_config=_profile().model_dump(mode='json'))
    with execution_scope(db, kind='experiment', config=cfg, budget_microusd=1000000):
        caller = job(db, 'draft-delegation')
        request = {'job_id': caller, 'plan_version_id': plan['version_id'], 'mandate_version': mandate['mandate_version']}
        task = ensure(db.conn, request)
        client = LiveModelClient(db, _profile(), budget_microusd=1000000)
        with job_scope(db, task, reference_existing=True):
            child = job(db, 'old-step-0')
            packet = {'protocol': 'experiment-preparation/v1', 'responsibility_policy': 'system-preparation/v1',
                      'plan_version_id': plan['version_id'], 'plan': plan['payload'],
                      'tool_schemas': tool_schemas(), 'history': [{'old_step': 0}]}
            bundle = implementation(plan['version_id'])
            bundle['analysis_definition'] = {**plan['payload']['analysis'], 'estimand': 'A proposed changed estimand'}
            bundle['files'] = {'main.py': 'print(0)', 'analysis.py': 'pass'}
            value = {'action': 'submit_implementation', 'reason': 'Propose an implementation with analysis changes', 'implementation': bundle}
            outputs.append(json.dumps(value))
            with job_scope(db, child):
                with pytest.raises(FrameworkError):
                    raw = service._model({**request, 'job_id': child}, 'implementation', client, packet, call_kind='preparation_step')
                    service._record_implementation({**request, 'job_id': child}, plan, PreparationStepV2.model_validate(raw).implementation, client, None)
        before = [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses')]
        money = RuntimeService(db.conn).budget()
        preview = candidate_outputs(db.conn, task)
        assert len(preview) == 1 and preview[0]['syntax'] is None
        result = recover_candidates(service, task, request)
        assert result['status'] == 'needs_design' and result['scientific_acceptance'] is False and len(sent) == 1
        assert RuntimeService(db.conn).budget() == money
        assert [dict(r) for r in db.fetchall('SELECT * FROM execution_raw_responses')] == before
        assert recover_candidates(service, task, request) is None
        candidates = DraftService(service, task, plan['version_id']).list()['candidates']
        assert len(candidates) == 1
        versions = [v['files']['main.py'] for v in candidates.values()]
        assert DraftService(service, task, plan['version_id']).read(versions[0])['text'] == 'print(0)'
        with pytest.raises(FrameworkError) as retired:
            OperationService(db.conn).preview_json_recovery(preview[0]['operation_id'])
        assert retired.value.code == 'json_recovery_ineligible'
