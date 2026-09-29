"""Journaled offline topic-to-paper workflow; all observations are synthetic."""
from __future__ import annotations

import json
import hashlib
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import native_proposal_fixture as native
import research_fixture as research
from edara.agent.api_analysis_skills import APIAnalysisCapabilityPack, ANALYSIS_CAPABILITIES
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_loop import NativeResearchLoop
from edara.agent.paper_phase import MANUSCRIPT_SECTIONS
from edara.agent.paper_skills import PaperCapabilityPack, PAPER_CAPABILITIES
from edara.agent.research_context import NativeResearchContext
from edara.agent.research_autonomy import build_research_plan_intent
from edara.agent.research_contracts import build_research_scope
from edara.agent.research_evidence_skills import build_research_topic_input
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.runtime_registration import CODECS, VALIDATORS
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef
from edara.agent.subject_api import SUBJECT_API_CAPABILITY, SUBJECT_CATALOG_SCHEMA
from edara.agent.subject_api_skills import SubjectAPIBatchExperimentSkill
from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root
from test_api_analysis import ContentPort, LocalFixtureExecutor, Model, plan
from test_subject_api import _collection_plan, _subject_runtime_config

NOW = native.NOW


class ConcentrationDiscovery(research.FakeDiscoveryProposer):
    def frame(self, topic):
        _, receipt, usage = super().frame(topic)
        return build_research_scope(topic=topic['topic'], intent=topic['intent'],
            objects=['aqueous assay'], tasks=['normalized concentration estimation'],
            methods=['blank correction'], mechanisms=['additive background removal'],
            constraints=['fixed calibration'], unknowns=['response outside the calibration range'],
            include=['source-bound calibration observations'], exclude=['clinical effectiveness']), receipt, usage

    def plan_queries(self, **kwargs):
        queries, receipt, usage = super().plan_queries(**kwargs)
        for query in queries:
            query.update(text='aqueous assay blank correction ' + query['purpose'].replace('_', ' '),
                         coverage_targets=['blank correction', 'calibration boundary'])
        return queries, receipt, usage


class ConcentrationSearch(research.FakeProviderSearch):
    def search(self, provider, query):
        rows = super().search(provider, query)
        for row in rows:
            row['title'] = ('Blank Correction of Aqueous Assays' if query['purpose'] == 'direct_validation'
                            else 'Calibration Limits of Aqueous Assays')
            if 'abstract' in row:
                row['abstract'] = 'Blank subtraction removes additive background within a fixed calibration range.'
        return rows


class ConcentrationParser:
    def parse(self, path):
        return dict(document_text='# Results\nBlank subtraction removes additive assay background '
            f'within the linear calibration range in source {path.stem[:12]}.\n'
            'The correction does not recover concentration outside the calibration range.\n',
            error_code=None, page_count=2, parser='fixture-parser', parser_version='1.0', status='parsed')


class ConcentrationAtoms(research.FakeAtomProposer):
    def extract_atoms(self, **kwargs):
        batches = super().extract_atoms(**kwargs)
        atoms = batches[0].rows
        for atom in atoms:
            atom.update(category='Analytical calibration', condition='Within the fixed linear calibration range',
                cross_domain_hooks='Background subtraction applies to bounded measurement tasks.',
                design_rationale='Subtract known blank response before estimating concentration.',
                detail_spec='Keep calibration fixed and subtract the blank once.',
                expected_effect='Blank subtraction removes additive assay background',
                limitation_notes='The observation does not establish validity outside calibration.',
                mechanism='Remove additive background with a fixed blank subtraction',
                technical_keyword='blank correction')
        return batches


class ConcentrationEvidence(research.FakeEvidenceProposer):
    def plan_evidence(self, **kwargs):
        needs, receipt, usage = super().plan_evidence(**kwargs)
        for need in needs:
            need['search_hint'] = 'independent blank correction and calibration boundary'
        return needs, receipt, usage

    def extract_statements(self, **kwargs):
        batches = super().extract_statements(**kwargs)
        statements = batches[0].rows
        for statement in statements:
            statement.update(statement='The source reports blank subtraction and its calibration limits.',
                             qualifiers=['aqueous assay', 'fixed calibration'])
        return batches


class ResearchTransport(native.ProposalTransport):
    def __init__(self, store, delegate):
        super().__init__(store, delegate)
        self.analysis = Model(self.identity, outcome='negative')
        self.operations = []
        self.reject_code_once = False

    def response(self, prompt_text):
        prompt = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
        operation = prompt['operation']
        self.operations.append(operation)
        if operation.startswith(('implement_', 'review_primary_', 'review_independent_')) or operation == 'review_scientific_results':
            payload = self.analysis.call(system='', prompt=json.dumps(prompt))[0]
            if operation == 'review_primary_analysis_code' and self.reject_code_once:
                self.reject_code_once = False
                return dict(accepted=False, issues=['Supply a hand-checkable known-answer case.'], known_cases=[])
            return payload
        if operation == 'compose_paper':
            materials = prompt['materials']
            claim_text = 'The two synthetic judgments have a mean of 0.25.'
            return dict(title='Synthetic observations: ' + materials['objective'],
                abstract='Two synthetic model judgments yield a mean of 0.25 in a bounded fixture.',
                sections={name: (claim_text + ' The synthetic sample cannot establish '
                    'population effects or deployment performance.' if name == 'results' else
                    'The mean judgment is 0.25. The synthetic sample cannot establish '
                    'population effects or deployment performance.') for name in MANUSCRIPT_SECTIONS},
                claims=[dict(text=claim_text,
                    status='supported', evidence_sha256=[materials['bindings']['primary_execution_sha256']],
                    citation_ids=[source['source_id'] for source in materials['sources']],
                    locations=[dict(section='results', paragraph=1)],
                    result_refs=[dict(execution_sha256=materials['bindings']['primary_execution_sha256'],
                                      quantity_key='mean', unit='fraction', value=0.25,
                                      lower_bound=None, upper_bound=None)])])
        if operation == 'review_paper':
            return dict(verdict='accepted', issues=[],
                checked_claim_ids=[claim['claim_id'] for claim in prompt['manuscript']['claims']])
        return super().response(prompt_text)


def open_store(path, *, source_manifest=None):
    codecs = tuple({(codec.kind, codec.schema): codec for codec in (*CODECS, *native.CODECS)}.values())
    return AgentStateStoreV2.create(path, codecs=codecs, validators=VALIDATORS,
        source_manifest=source_manifest or {'fixture': 'Offline native topic-to-paper; synthetic evidence and judgments.'})


def setup(store, compiler, *, topic='correction', revise=False, reject_code=False, gap_mode=None,
          target='exploratory-experiment', role_limits=None, initialize=True):
    original_payload = native.c.f.payload

    def task_payload(store, **kwargs):
        root = original_payload(store, **kwargs)
        if topic == 'concentration':
            text = 'Estimate the normalized concentration of an aqueous assay after a fixed blank correction.'
            captured = build_research_topic_input(topic='Aqueous assay concentration judgments', intent=text,
                source_id='concentration-fixture', source_sha256=hashlib.sha256(text.encode()).hexdigest(), source_text=text)
            root['initial_input_capsules'] = [store.put_object('research_artifact', captured).as_dict()]
            root['objective'] = text
        return root

    def initialize_api_task(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['schema_version'] = 'edara.api-research-config/v1'
        config['control']['target'] = target
        subject_config = _subject_runtime_config()
        subject_config['identity'] = dict(ContentPort.identity)
        subject_config['billing_policy']['pricing'][0].update(
            model='subject-a', response_model_aliases=['subject-a'])
        config['subject_api'] = dict(schema_version=SUBJECT_CATALOG_SCHEMA,
                                    ports={'subject-a': subject_config})
        config['paper'] = dict(schema_version='edara.paper-runtime-config/v1', language='en',
            tectonic_executable=str(compiler))
        config['research_cycle'] = dict(schema_version='edara.research-cycle-config/v1', completion='policy_stop')
        config['control']['limits'].update(max_steps=256, max_executor_calls=224)
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        root['allowed_capabilities'] = sorted(set(root['allowed_capabilities']) | set(ANALYSIS_CAPABILITIES)
            | set(PAPER_CAPABILITIES) | {SUBJECT_API_CAPABILITY})
        root['permission_ceiling'].update(subject_api=True, external_execution=True)
        root['hard_budget'].update(max_model_calls=256, max_plan_nodes=256, max_plan_deltas=256,
                                   max_cost_microusd=1000000)
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        for role in auth['roles'].values():
            role.update(max_calls=128, max_input_tokens=900000, max_output_tokens=300000,
                        request_input_token_bound=80000)
        for role, limits in (role_limits or {}).items():
            auth['roles'][role].update(limits)
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        initialize_task(store, root)

    with ExitStack() as patches:
        patches.enter_context(patch.object(native, 'initialize_task', initialize_api_task))
        patches.enter_context(patch.object(native, 'ProposalTransport', ResearchTransport))
        patches.enter_context(patch.object(native.c.f, 'payload', task_payload))
        if topic == 'concentration':
            for name, replacement in [('FakeDiscoveryProposer', ConcentrationDiscovery),
                    ('FakeProviderSearch', ConcentrationSearch), ('FakeAtomProposer', ConcentrationAtoms),
                    ('FakeEvidenceProposer', ConcentrationEvidence)]:
                patches.enter_context(patch.object(research, name, replacement))
            patches.enter_context(patch.object(native.c.f, 'Parser', ConcentrationParser))
        loop, policy, transports = native.setup(store, initialize=initialize)
    if gap_mode is not None:
        evidence_reviewer = loop.registry.resolve('evidence.relation.review').reviewer
        evidence_reviewer.include_bounds = False
        if gap_mode == 'supplement':
            original_review = evidence_reviewer.review_relations

            def review_then_expand(**kwargs):
                result = original_review(**kwargs)
                evidence_reviewer.include_bounds = True
                return result

            evidence_reviewer.review_relations = review_then_expand
        elif gap_mode == 'admit':
            intent = build_research_plan_intent(question='Describe the bounded synthetic observations.',
                evidence_goals=['Use the reviewed direct support for a limited descriptive experiment.'],
                priorities=['Retain the missing boundary evidence in the interpretation.'],
                strategy='boundary_first', uncertainties=['Boundary-condition evidence remains incomplete.'])

            def choose_admission(view, default):
                return next((action for action in view['legal_actions']
                    if action['action_id'] == 'agent.proposal.admit'), default)

            def explain_admission(view, selected, decision):
                if selected['action_id'] == 'agent.proposal.admit':
                    decision['research_intent'] = {key: value for key, value in intent.items()
                        if key not in {'schema_version', 'intent_id'}}
                return decision

            policy.transport.choose_action = choose_admission
            policy.transport.decision_transform = explain_admission
        else:
            raise ValueError('Unknown gap fixture mode.')
    previous_choice = policy.transport.choose_action

    def choose_result_cycle(view, default):
        if previous_choice is not None:
            default = previous_choice(view, default)
        return next(
            (
                action for action in view["legal_actions"]
                if action.get("cycle_action") == "prepare_paper"
            ),
            default,
        )

    policy.transport.choose_action = choose_result_cycle
    root = read_task_root(store.view())
    workspace = ResearchWorkspaceV2(store,
        input_refs=[ObjectRef.parse(ref) for ref in root['initial_input_capsules']])
    collection = _collection_plan()
    collection.update(prompt_template='Estimate the normalized error in this bounded correction case.',
        materials=['The local correction is fixed; this fixture has no population inference.'],
        metrics=['error'])
    collection['items'] = [dict(item_id='first', prompt='Estimate normalized error after the fixed correction.',
                                ground_truth={'error': 0.25})]
    transports[0].delegate.experiment_extra.update(execution_target='subject_api', subject_api=collection,
        analysis_plan=plan(), repetitions=1, metrics=['error'],
        measurements=[dict(metric='error', definition='Observed normalized error judgment.',
            inputs=['raw subject responses'], aggregation='Mean numeric judgment.',
            interpretation='A descriptive synthetic observation.')])
    if topic == 'concentration':
        collection.update(prompt_template='Estimate normalized concentration using the fixed calibration.',
            materials=['The blank has been subtracted. Report only a normalized concentration.'], metrics=['concentration'],
            stop_conditions=['Stop after the two declared judgments.'])
        collection['agents'][0]['role_prompt'] = 'Estimate normalized assay concentration.'
        collection['agents'][1]['role_prompt'] = 'Check the normalized assay concentration.'
        collection['items'] = [dict(item_id='first', prompt='Estimate concentration for the bounded assay.',
                                    ground_truth={'concentration': 0.25})]
        transports[0].delegate.hypothesis_extra.update(mechanism='Blank subtraction removes additive background.',
            intervention='Subtract the fixed blank before estimating normalized concentration.',
            observable_prediction='Concentration judgments reflect the blank-corrected assay response.',
            falsification_rule='A result outside the calibration range is inconclusive.',
            rival_explanation='A shared numerical default may explain matching subject judgments.',
            scope='A synthetic assay within the fixed calibration range.',
            assumptions=['The declared calibration remains fixed.'], unknowns=['Behavior outside calibration is unknown.'])
        transports[0].delegate.method_extra.update(mechanism='Remove the declared blank signal.',
            inputs=['assay response', 'blank signal'], outputs=['normalized concentration'],
            intervention_location='Before concentration estimation.',
            baseline_difference='A single fixed blank subtraction.', formalism='c = (response - blank) / calibration',
            excluded_complexity=['No biological or clinical inference.'])
        transports[0].delegate.experiment_extra.update(research_question='What concentration do the synthetic subjects report?',
            claim='The fixed assay receives bounded descriptive concentration judgments.',
            development_split='One declared synthetic assay case.',
            baselines=['The declared fixed calibration.'], ablations=['No ablation is inferred from this sample.'],
            comparators=['The declared normalized concentration.'],
            independent_variables=['Fixed blank-corrected assay response.'],
            dependent_variables=['normalized concentration'], metrics=['concentration'],
            control_variables=['calibration', 'blank subtraction', 'request parameters'],
            procedures=[dict(step_id='prepare-assay', operation='prepare_data',
                inputs=['fixture-dataset'], procedure='Freeze the synthetic assay prompt and calibration.',
                parameters=[], outputs=['prepared assay'], depends_on=[]),
                dict(step_id='collect', operation='run_conditions', inputs=['prepared assay'],
                procedure='Collect one independent concentration judgment from each of two subjects.',
                parameters=[], outputs=['raw subject responses'], depends_on=['prepare-assay']),
                dict(step_id='measure', operation='measure', inputs=['raw subject responses'],
                procedure='Compute the arithmetic mean and report only descriptive uncertainty.',
                parameters=[], outputs=['metrics.json', 'decision.json'], depends_on=['collect'])],
            seeds=[11], stop_conditions=['Stop after the two declared judgments.'],
            success_rule='Record both judgments and their arithmetic mean.',
            failure_interpretation='Missing or nonnumeric judgments prevent the declared summary.',
            inconclusive_interpretation='The small synthetic sample cannot support population inference.',
            measurements=[dict(metric='concentration', definition='Normalized reported concentration.',
                inputs=['raw subject responses'], aggregation='Arithmetic mean.', interpretation='Descriptive only.')])
        transports[1].analysis.outcome = 'inconclusive'
    if revise:
        reviewer_delegate = transports[1].delegate
        reviewer_delegate.design_findings = [dict(rule_id='experiment_unidentifiable', evidence_ids=[],
            message='State explicitly that the small sample permits no population inference.')]

        def revise_linked(**kwargs):
            reviewer_delegate.design_findings = []
            return (dict(hypothesis=None, method=None, experiment=dict(
                inconclusive_interpretation='Two synthetic observations permit no population inference.'),
                responses=[dict(issue_id=issue['issue_id'], response='Bounded the descriptive interpretation.')
                    for issue in kwargs['issues']], reason='Make the uncertainty limitation explicit.'), None, {})

        transports[0].delegate.revise_linked_design = revise_linked
    transports[1].reject_code_once = reject_code
    subject = ContentPort()
    subject.raw = subject.raw.replace(b'risk_score', b'concentration' if topic == 'concentration' else b'error')
    proposer, reviewer = loop.model_ports[-2:]
    skills = [SubjectAPIBatchExperimentSkill(workspace, subject),
        *APIAnalysisCapabilityPack(workspace, proposer, reviewer, transports[0].identity,
            transports[1].identity, LocalFixtureExecutor(), store.run_dir/'analysis').skills(),
        *PaperCapabilityPack(workspace, proposer, reviewer,
            transports[0].identity, transports[1].identity).skills()]
    context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0, len(text))],
                                   mode='lexical_baseline')
    policy.context_factory = context
    for model in loop.model_ports:
        model.context_factory = context
    return NativeResearchLoop(store, registry=loop.registry.extend(skills), model_ports=loop.model_ports,
                              research_context=context), policy, subject, transports


def fake_compiler(monkeypatch, tmp_path):
    """Replace only Tectonic; the fixed analysis program still executes normally."""
    import edara.agent.paper_skills as paper
    compiler = tmp_path/'fixture-tectonic.exe'
    compiler.write_bytes(b'offline compiler fixture')
    original = paper.subprocess.run
    calls = []

    def run(arguments, **kwargs):
        if Path(arguments[0]) != compiler:
            return original(arguments, **kwargs)
        calls.append(list(arguments))
        directory = Path(arguments[2])
        assert arguments[1] == '--outdir'
        assert '\\section{Results}' in (directory/'paper.tex').read_text()
        assert (directory/'claim-evidence.json').is_file()
        (directory/'paper.pdf').write_bytes(b'%PDF-1.4\n% Synthetic compiler fixture\n%%EOF\n')
        return SimpleNamespace(returncode=0, stdout='Offline compiler fixture.', stderr='')

    monkeypatch.setattr(paper.subprocess, 'run', run)
    return compiler, calls
