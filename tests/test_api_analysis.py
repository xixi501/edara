import copy
import json
import subprocess
import sys

import pytest

from edara.agent import api_analysis as analysis
from edara.agent.api_analysis_skills import APIAnalysisCapabilityPack
from edara.agent.runtime_registration import CODECS
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2
from edara.agent.subject_api import SubjectCallResult, validate_subject_call_transition
from edara.errors import ArtifactValidationError
from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY, USAGE, _model_receipt
from test_subject_api import CollectionPort, _collection_fixture, _collection_plan


def plan():
    return dict(schema_version=analysis.PLAN_SCHEMA, question='How large is the mean judgment?',
        unit_of_analysis='One independent participant response.', metrics='Mean numeric model judgment.',
        comparisons='Compare the mean against the frozen reference of 0.5.',
        uncertainty='Report the observed mean only; no population inference from the small fixture.',
        missing_data_rule='A missing response makes the mean unavailable.',
        oracle_registry_id=analysis.ORACLE_REGISTRY_ID,
        critical_quantities=[dict(key='mean', definition='Arithmetic mean of all observed values.',
            unit='fraction', absolute_tolerance=1e-12, relative_tolerance=1e-12)],
        external_validation_cases=[dict(name='unequal hand-computable mean',
            observations=[{'model_content': '{"judgment": 0.2}'},
                          {'model_content': '{"judgment": 0.8}'}],
            expected=result(0.5))])


def result(value=0.25, n=2):
    return dict(schema_version=analysis.RESULT_SCHEMA,
        quantities=[dict(key='mean', value=value, unit='fraction', n=n,
                         missing_reason='Missing response.' if value is None else None)], limitations=[])


def native_plan():
    value = plan()
    value.update(schema_version=analysis.PLAN_SCHEMA_V2, oracle_parameters=dict(analysis.MEAN_PARAMETERS))
    for case in value['external_validation_cases']:
        case.pop('expected')
    return value


def test_native_analysis_forbids_model_expected_and_keeps_harness_answers_hidden():
    value = native_plan()
    assert analysis.oracle_capability(value)['supported']
    registry = analysis.fixed_oracle_registry(value)
    assert registry['cases'][0]['expected'] == result(0.5)
    assert registry['cases'][1]['expected']['quantities'][0]['value'] == pytest.approx(0.4)
    assert 'expected' not in analysis.model_visible_plan(value)['external_validation_cases'][0]
    value['external_validation_cases'][0]['expected'] = result(0.5)
    with pytest.raises(ArtifactValidationError, match='case fields'):
        analysis.validate_plan(value)


@pytest.mark.parametrize('native', [False, True])
def test_new_collection_rejects_legacy_plan_before_any_subject_call(tmp_path, native):
    from test_subject_api import _store
    from edara.agent.subject_api_skills import SubjectAPIBatchExperimentSkill
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, _, old_call = _collection_fixture(store, _collection_plan(), port,
            analysis_plan=native_plan() if native else plan())
        skill = SubjectAPIBatchExperimentSkill(workspace, port, require_structured_plan=True)
        call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id=old_call['plan_node_id'], granted_permissions=skill.skill_spec['required_permissions'],
            inputs=old_call['inputs'], created_at=old_call['created_at'])
        if native:
            assert skill.execute(call)['status'] == 'completed'
            assert len(port.calls) == 2
        else:
            before = store.head()
            with pytest.raises(analysis.OracleUnavailable, match='plan v2'):
                skill.execute(call)
            assert store.head() == before and not port.calls
            assert not store.view().references('subject_calls')


@pytest.mark.parametrize('field,value', [('input_field', 'model_content.brier'), ('aggregation', 'median'),
    ('analysis_unit', 'scenario'), ('comparison', 'paired_difference'), ('missing', 'drop_missing')])
def test_native_oracle_checks_mean_semantics_before_subject_collection(tmp_path, field, value):
    from test_subject_api import _store
    frozen = native_plan()
    frozen['oracle_parameters'][field] = value
    port = CollectionPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(), port, analysis_plan=frozen)
        before = store.head()
        with pytest.raises(analysis.OracleUnavailable):
            skill.execute(call)
        assert not port.calls and not store.view().references('subject_calls')
        assert store.head() == before


def test_harness_cases_detect_two_implementations_with_the_same_constant_bug():
    frozen = native_plan()
    common_wrong = result(0.5)
    assert analysis.compare_results(frozen, common_wrong, common_wrong)['passed']
    expected = analysis.fixed_oracle_registry(frozen)['cases'][1]['expected']
    assert not analysis.compare_results(frozen, common_wrong, expected, known_case=True)['passed']


def test_fixed_oracle_registry_derives_expected_without_plan_answer():
    frozen = plan()
    frozen['oracle_registry_id'] = analysis.ORACLE_REGISTRY_ID
    frozen['external_validation_cases'][0]['expected'] = result(0.99)
    registry = analysis.fixed_oracle_registry(frozen)
    assert registry['registry_id'] == analysis.ORACLE_REGISTRY_ID
    assert registry['source'].endswith('mean.v1')
    assert registry['cases'][0]['expected'] == result(0.5)
    assert analysis.model_visible_plan(frozen)['external_validation_cases'][0]['expected'].startswith('harness-owned')


def test_fixed_oracle_registry_rejects_unknown_registry():
    frozen = plan()
    frozen['oracle_registry_id'] = 'unknown'
    assert analysis.validate_plan(frozen)['oracle_registry_id'] == 'unknown'
    assert analysis.oracle_capability(frozen)['reason'] == 'unsupported_oracle_registry'


@pytest.mark.parametrize('mutator,reason', [
    (lambda value: value.pop('oracle_registry_id'), 'missing_oracle_registry'),
    (lambda value: value.update(oracle_registry_id='other-v1'), 'unsupported_oracle_registry'),
    (lambda value: (value.update(critical_quantities=[dict(key='median', definition='Median.',
        unit='fraction', absolute_tolerance=1e-12, relative_tolerance=1e-12)]),
        [case['expected']['quantities'][0].update(key='median')
         for case in value['external_validation_cases']]),
     'unsupported_quantity_shape'),
])
def test_oracle_capability_reports_gap_without_rewriting_scientific_plan(mutator, reason):
    frozen = plan()
    mutator(frozen)
    capability = analysis.oracle_capability(frozen)
    assert capability['supported'] is False
    assert capability['reason'] == reason
    with pytest.raises(ArtifactValidationError, match='Oracle capability gap'):
        analysis.fixed_oracle_registry(frozen)


def test_fixed_oracle_registry_distinguishes_hardcoded_current_case():
    frozen = plan()
    frozen['external_validation_cases'] = [
        frozen['external_validation_cases'][0],
        dict(name='different judgment pair', observations=[
            {'model_content': '{"judgment": 0.1}'},
            {'model_content': '{"judgment": 0.3}'},
        ], expected=result(0.5)),
    ]
    registry = analysis.fixed_oracle_registry(frozen)
    hardcoded = result(0.5)
    assert analysis.compare_results(frozen, hardcoded, registry['cases'][0]['expected'], known_case=True)['passed']
    assert not analysis.compare_results(frozen, hardcoded, registry['cases'][1]['expected'], known_case=True)['passed']


@pytest.mark.parametrize('value', [0.8, 0.2, 0.5])
def test_comparison_accepts_positive_negative_and_null_effects(value):
    assert analysis.compare_results(plan(), result(value), result(value))['passed']


@pytest.mark.parametrize('changed,reason', [
    ({'value': None, 'missing_reason': 'Missing data.'}, 'missing_data'),
    ({'value': 0.9}, 'value_mismatch'), ({'n': 1}, 'sample_size_mismatch'),
    ({'unit': 'percent'}, 'unit_mismatch')])
def test_recomputation_cannot_hide_missing_or_disagreeing_results(changed, reason):
    other = result()
    other['quantities'][0].update(changed)
    checked = analysis.compare_results(plan(), result(), other)
    assert not checked['passed'] and checked['checks'][0]['reason'] == reason


@pytest.mark.parametrize('invalid', [float('nan'), float('inf'), True])
def test_result_rejects_non_numeric_or_non_finite_observations(invalid):
    with pytest.raises(ArtifactValidationError):
        analysis.validate_result(result(invalid))


SOURCE = '''import argparse, json
p = argparse.ArgumentParser()
p.add_argument('--input'); p.add_argument('--output')
a = p.parse_args()
data = json.load(open(a.input))
values = [next(iter(json.loads(row['model_content']).values())) for row in data['observations']]
output = {'schema_version':'edara.api-analysis-result/v1',
 'quantities':[{'key':'mean','value':sum(values)/len(values),'unit':'fraction','n':len(values),'missing_reason':None}],
 'limitations':[]}
json.dump(output, open(a.output, 'w'))
'''


class Model:
    def __init__(self, identity, *, outcome='inconclusive', mismatch=False):
        self.identity, self.outcome, self.mismatch = identity, outcome, mismatch
        self.prompts = []

    def call(self, *, system, prompt):
        prompt = json.loads(prompt)
        self.prompts.append(prompt)
        operation = prompt['operation']
        material = prompt['material']
        if operation.startswith('implement_'):
            source = SOURCE
            if self.mismatch and operation == 'implement_independent_analysis':
                source = source.replace('sum(values)/len(values)', 'sum(values)/len(values)+0.1')
            payload = dict(code=source)
        elif operation.endswith('_analysis_code'):
            known = copy.deepcopy(material['input_shape'])
            expected = result(0.35 if self.mismatch and operation.startswith('review_independent') else 0.25)
            payload = dict(accepted=True, issues=[], known_cases=[dict(name='two equal judgments',
                input=known, expected=expected)])
        else:
            assert operation == 'review_scientific_results'
            payload = dict(scientifically_valid=True, outcome=self.outcome,
                conclusions=['The observed mean is 0.25.'], limitations=['Small synthetic sample.'], issues=[])
        role = 'research_proposer' if self.identity == PROPOSER_IDENTITY else 'research_reviewer'
        return payload, _model_receipt(self.identity, role=role, label=operation), dict(USAGE)


class LocalFixtureExecutor:
    """Test-only execution of the hardcoded fixture source; never model input."""
    image = 'sha256:' + 'a' * 64

    def execute(self, *, operation_directory, source_directory, input_directory, **kwargs):
        source = (source_directory/'analyze.py').read_text()
        assert source in {SOURCE, SOURCE.replace('sum(values)/len(values)', 'sum(values)/len(values)+0.1')}
        output = operation_directory/'outputs'
        output.mkdir(parents=True, exist_ok=True)
        process = subprocess.run([sys.executable, '-I', str(source_directory/'analyze.py'),
            '--input', str(input_directory/'manifest.json'), '--output', str(output/'result.json')],
            capture_output=True, timeout=10)
        return dict(state='removed', result=dict(exit_code=process.returncode, source_unchanged=True))


def test_hardcoded_program_fails_a_hidden_distinguishing_oracle_case(tmp_path):
    frozen = plan()
    frozen['external_validation_cases'] = [
        dict(name='current case', observations=[{'model_content': '{"judgment": 0.2}'},
            {'model_content': '{"judgment": 0.8}'}], expected=result(0.5)),
        dict(name='distinguishing case', observations=[{'model_content': '{"judgment": 0.1}'},
            {'model_content': '{"judgment": 0.3}'}], expected=result(0.2)),
    ]
    registry = analysis.fixed_oracle_registry(frozen)
    source = tmp_path / 'analyze.py'
    source.write_text(SOURCE.replace('sum(values)/len(values)', '0.5'), encoding='utf-8')
    outcomes = []
    for index, (case, manifest) in enumerate(zip(
            registry['cases'], analysis.external_validation_manifests(frozen, registry))):
        input_path = tmp_path / f'manifest-{index}.json'
        output_path = tmp_path / f'result-{index}.json'
        input_path.write_text(json.dumps(manifest), encoding='utf-8')
        process = subprocess.run([sys.executable, '-I', str(source), '--input', str(input_path),
            '--output', str(output_path)], capture_output=True, text=True, timeout=10)
        assert process.returncode == 0, process.stderr
        outcomes.append(analysis.compare_results(
            frozen, json.loads(output_path.read_text(encoding='utf-8')), case['expected'], known_case=True))
    assert outcomes[0]['passed'] is True
    assert outcomes[1]['passed'] is False


class ContentPort(CollectionPort):
    def invoke(self, **kwargs):
        captured = super().invoke(**kwargs)
        content = json.loads(self.raw)['choices'][0]['message']['content']
        return SubjectCallResult(self.raw, content, captured.usage, captured.receipt)


def run_skill(skill, store, values):
    spec = skill.skill_spec
    values = {'revision_feedback_sha256': '0' * 64, **values}
    invocation = build_skill_invocation(skill_spec=spec, source_state_ref=store.head().as_dict(),
        plan_node_id='test-' + spec['capability_id'], granted_permissions=spec['required_permissions'],
        inputs={key: values[key] for key in spec['input_schema']}, created_at='2026-09-17T00:00:00Z')
    return skill.execute(invocation)


@pytest.mark.parametrize('field,outcome', [('risk_score', 'negative'), ('concentration', 'inconclusive')])
def test_collection_flows_through_reviewed_analysis_and_independent_recomputation(tmp_path, field, outcome):
    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        port = ContentPort()
        port.raw = port.raw.replace(b'risk_score', field.encode())
        collection_plan = _collection_plan()
        collection_plan['items'][0].update(prompt='Estimate the ' + field, ground_truth={field: 0.25})
        workspace, collect, call = _collection_fixture(store, collection_plan, port, analysis_plan=plan())
        collected = collect.execute(call)
        values = dict(execution_card_sha256=call['inputs']['execution_card_sha256'],
            collection_sha256=collected['outputs']['collection_sha256'],
            analysis_plan_sha256=workspace.write_json(plan())['sha256'])
        proposer, reviewer = Model(PROPOSER_IDENTITY), Model(REVIEWER_IDENTITY, outcome=outcome)
        skills = APIAnalysisCapabilityPack(workspace, proposer, reviewer, PROPOSER_IDENTITY,
            REVIEWER_IDENTITY, LocalFixtureExecutor(), tmp_path/'analysis').skills()
        for skill in skills:
            output = run_skill(skill, store, values)
            values.update(output['outputs'])
        review = workspace.read_json(values['result_review_sha256'])
        assert review['scientifically_valid'] and review['outcome'] == outcome
        assert values['passed']
        independent_prompt = next(p for p in proposer.prompts if p['operation'] == 'implement_independent_analysis')
        assert set(independent_prompt['material']) == {'analysis_plan', 'raw_data'}
        serialized = json.dumps(independent_prompt)
        assert 'primary_execution_sha256' not in serialized and 'code_sha256' not in serialized
        assert json.loads(independent_prompt['material']['raw_data']['observations'][0]['model_content']) == {field: 0.25}
        store.verify()


def test_disagreeing_independent_implementation_blocks_scientific_review(tmp_path):
    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        workspace, collect, call = _collection_fixture(store, _collection_plan(), CollectionPort(), analysis_plan=plan())
        collected = collect.execute(call)
        values = dict(execution_card_sha256=call['inputs']['execution_card_sha256'],
            collection_sha256=collected['outputs']['collection_sha256'],
            analysis_plan_sha256=workspace.write_json(plan())['sha256'])
        proposer, reviewer = Model(PROPOSER_IDENTITY, mismatch=True), Model(REVIEWER_IDENTITY, mismatch=True)
        skills = APIAnalysisCapabilityPack(workspace, proposer, reviewer, PROPOSER_IDENTITY,
            REVIEWER_IDENTITY, LocalFixtureExecutor(), tmp_path/'analysis').skills()
        for skill in skills[:-1]:
            values.update(run_skill(skill, store, values)['outputs'])
        assert not values['passed']
        verification = workspace.read_json(values['verification_sha256'])
        assert verification['checks'][0]['reason'] == 'execution_failed'
        with pytest.raises(ArtifactValidationError, match='matching critical quantities'):
            run_skill(skills[-1], store, values)
        assert all(p['operation'] != 'review_scientific_results' for p in reviewer.prompts)


def test_analysis_context_cannot_retrieve_primary_code_or_answers():
    from edara.agent.research_context import context_sources
    from types import SimpleNamespace
    view = SimpleNamespace(get=lambda *_: {'invocation': {'capability_id': 'analysis.independent.generate'}})
    assert context_sources(view, role='proposer', invocation_id='independent') == (set(), set())


def test_analysis_plan_cannot_change_after_collection(tmp_path):
    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        workspace, collect, call = _collection_fixture(store, _collection_plan(), CollectionPort(), analysis_plan=plan())
        values = dict(collect.execute(call)['outputs'])
        changed = dict(plan(), comparisons='A different comparison selected after seeing the data.')
        values['analysis_plan_sha256'] = workspace.write_json(changed)['sha256']
        proposer, reviewer = Model(PROPOSER_IDENTITY), Model(REVIEWER_IDENTITY)
        skill = APIAnalysisCapabilityPack(workspace, proposer, reviewer, PROPOSER_IDENTITY,
            REVIEWER_IDENTITY, LocalFixtureExecutor(), tmp_path/'analysis').skills()[0]
        with pytest.raises(ArtifactValidationError, match='reviewed execution card'):
            run_skill(skill, store, values)
        assert proposer.prompts == []


@pytest.mark.parametrize('change_collection', [False, True])
def test_reviewed_analysis_revision_reuses_only_unchanged_collection(tmp_path, change_collection):
    from edara.agent.contracts import canonical_json_bytes
    import hashlib

    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        port = ContentPort()
        workspace, collect, call = _collection_fixture(store, _collection_plan(), port, analysis_plan=plan())
        values = dict(collect.execute(call)['outputs'])
        original = workspace.read_json(values['execution_card_sha256'])
        revised = copy.deepcopy(original)
        revised['analysis_plan']['uncertainty'] = 'Describe this sample without population inference; revised after collection.'
        if change_collection:
            revised['subject_api']['items'][0]['prompt'] = 'A different data collection question.'
        revised['experiment_plan_sha256'] = 'd'*64
        body = {key: value for key,value in revised.items() if key != 'card_id'}
        revised['card_id'] = 'complete-execution-card-' + hashlib.sha256(canonical_json_bytes(body)).hexdigest()
        values.update(execution_card_sha256=workspace.write_json(revised)['sha256'],
                      analysis_plan_sha256=workspace.write_json(revised['analysis_plan'])['sha256'])
        proposer, reviewer = Model(PROPOSER_IDENTITY), Model(REVIEWER_IDENTITY)
        skill = APIAnalysisCapabilityPack(workspace, proposer, reviewer, PROPOSER_IDENTITY,
            REVIEWER_IDENTITY, LocalFixtureExecutor(), tmp_path/'analysis').skills()[0]
        if change_collection:
            with pytest.raises(ArtifactValidationError, match='different collection conditions'):
                run_skill(skill, store, values)
            assert not proposer.prompts
        else:
            run_skill(skill, store, values)
            visible = dict(revised['analysis_plan'])
            visible['external_validation_cases'] = [
                {'name': case['name'], 'observations': case['observations'],
                 'expected': 'harness-owned; withheld from the implementation model'}
                for case in revised['analysis_plan']['external_validation_cases']
            ]
            assert proposer.prompts[0]['material']['analysis_plan'] == visible
            assert proposer.prompts[0]['material']['raw_data']['collection']['execution_card_sha256'] == call['inputs']['execution_card_sha256']
        assert len(port.calls) == 2


def test_missing_observations_remain_explicit_in_analysis_manifest(tmp_path):
    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        collection_plan = _collection_plan(protocol='sequential', rounds=2)
        workspace, collect, call = _collection_fixture(store, collection_plan,
            CollectionPort(failure_call=1), analysis_plan=plan())
        values = collect.execute(call)['outputs']
        manifest = analysis.input_manifest(workspace, values['collection_sha256'], plan())
        assert manifest['collection']['status'] == 'incomplete'
        blocked = [row for row in manifest['observations'] if row['status'] == 'blocked']
        assert blocked and all(row['model_content'] is None and row['response'] is None for row in blocked)
        assert not analysis.compare_results(plan(), result(None, n=0), result(None, n=0))['passed']


def test_missing_data_known_answer_can_pass_without_approving_missing_real_data():
    missing = result(None, n=0)
    assert analysis.compare_results(plan(), missing, missing, known_case=True)['passed']
    assert not analysis.compare_results(plan(), missing, missing)['passed']


def test_reviewer_diagnostic_known_answer_does_not_override_harness_case(tmp_path):
    class WrongKnownAnswer(Model):
        def call(self, **kwargs):
            payload, receipt, usage = super().call(**kwargs)
            if 'known_cases' in payload:
                payload['known_cases'][0]['expected'] = result(0.75)
            return payload, receipt, usage

    class RecordingExecutor(LocalFixtureExecutor):
        def __init__(self):
            self.kinds = []

        def execute(self, **kwargs):
            self.kinds.append(kwargs['kind'])
            return super().execute(**kwargs)

    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        workspace, collect, call = _collection_fixture(store, _collection_plan(), CollectionPort(), analysis_plan=plan())
        values = dict(collect.execute(call)['outputs'])
        executor = RecordingExecutor()
        skills = APIAnalysisCapabilityPack(workspace, Model(PROPOSER_IDENTITY), WrongKnownAnswer(REVIEWER_IDENTITY),
            PROPOSER_IDENTITY, REVIEWER_IDENTITY, executor, tmp_path/'analysis').skills()
        for skill in skills[:3]:
            values.update(run_skill(skill, store, values)['outputs'])
        execution = workspace.read_json(values['primary_execution_sha256'])
        assert executor.kinds == ['trial', 'formal']
        assert values['passed'] and execution['result'] is not None
        assert execution['known_case_checks'][0]['passed'] is True


def test_analysis_revision_receives_own_rejection_without_other_implementation(tmp_path):
    class RejectOnce(Model):
        def call(self, **kwargs):
            payload, receipt, usage = super().call(**kwargs)
            if 'known_cases' in payload:
                payload.update(accepted=False, issues=['Use the frozen unit of analysis.'], known_cases=[])
            return payload, receipt, usage

    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS,
            validators={'subject_calls': validate_subject_call_transition}, source_manifest={'fixture': 'analysis'}) as store:
        workspace, collect, call = _collection_fixture(store, _collection_plan(), CollectionPort(), analysis_plan=plan())
        values = dict(collect.execute(call)['outputs'])
        proposer = Model(PROPOSER_IDENTITY)
        skills = APIAnalysisCapabilityPack(workspace, proposer, RejectOnce(REVIEWER_IDENTITY),
            PROPOSER_IDENTITY, REVIEWER_IDENTITY, LocalFixtureExecutor(), tmp_path/'analysis').skills()
        for skill in skills[3:5]:
            values.update(run_skill(skill, store, values)['outputs'])
        feedback_sha = values['independent_code_review_sha256']
        values['revision_feedback_sha256'] = feedback_sha
        run_skill(skills[3], store, values)
        revision = proposer.prompts[-1]['material']['revision']
        assert revision['code_review']['issues'] == ['Use the frozen unit of analysis.']
        assert revision['previous_code'] == SOURCE
        assert 'primary' not in json.dumps(revision)
        before = len(proposer.prompts)
        with pytest.raises(ArtifactValidationError, match='frozen plan or role'):
            run_skill(skills[0], store, values)
        assert len(proposer.prompts) == before
