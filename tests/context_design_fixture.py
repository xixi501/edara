"""Source-only fixtures for bounded reading and whole-goal design acceptance."""
import hashlib
import json
import base64

import api_research_fixture as api
import research_fixture as research
from edara.agent.research_contracts import build_research_scope
from edara.agent.research_evidence_skills import build_research_topic_input

GOALS = {
    'risk': ('Low-probability judgments and risk decisions',
        'Compare single-agent judgments, independent aggregation and interactive discussion. '
        'Measure probability error separately from decision loss on synthetic non-gambling cases. '
        'Allow positive, negative and inconclusive findings; do not infer real black-swan prediction.'),
    'concentration': ('Aqueous assay concentration judgments',
        'Estimate normalized concentration after blank correction within a fixed calibration. '
        'Assess out-of-calibration failures separately; do not infer clinical effectiveness.'),
}
FACTS = {
    'risk': ('Independent judgments avoid shared initial discussion.',
             'Discussion exposes participants to shared arguments.',
             'Negative replication: discussion worsened probability error in the rarest cases.'),
    'concentration': ('Blank subtraction removes additive assay background.',
                      'Calibration is fixed before any sample measurement.',
                      'Negative replication: correction failed outside the linear calibration range.'),
}
# Distinct descriptions of source documentation, not padding with repeated text.
DETAILS = (
    'The source identifies the provenance of the simulated cases and separates them from observed outcomes.',
    'A table describes the public archive used to construct the candidate examples for the demonstration.',
    'The accompanying appendix explains how descriptive labels were assigned to the individual records.',
    'A diagram places the measurement stage after preparation and before any downstream interpretation.',
    'The authors describe the original motivation for collecting this particular type of demonstration.',
    'The supplement lists the archived artifacts available for inspecting the reported calculation.',
    'The narrative distinguishes the explanatory example from a claim about a wider target population.',
    'Source annotations identify which quantities were supplied and which quantities were produced.',
    'A separate paragraph explains the historical terminology used to name the illustrated comparison.',
    'The documentation contains descriptive captions for the figures and references to earlier sections.',
    'The appendix records the correspondence between the example identifiers and their source locations.',
    'The last table illustrates how a reader can follow the calculation from the documented inputs.',
    'The archive distinguishes a case identifier from its presentation order, so shuffled displays remain traceable.',
    'A worked example records the numerical rounding convention used when displaying intermediate values.',
    'The sampling notes explain why two superficially similar records were retained as separate observations.',
    'A glossary separates a participant response from the externally specified quantity being estimated.',
    'The data dictionary defines the units attached to each observed variable and the representation of missing values.',
    'The report lists alternative explanations that a reader should consider before interpreting an apparent improvement.',
    'A supplementary index links the individual paragraphs to the archived version of the study protocol.',
    'The measurement notes describe how malformed responses are recorded without substituting plausible numbers.',
    'The source records the allocation of examples before describing any observations made during the comparison.',
    'A reporting table distinguishes descriptive estimates from claims requiring additional independent replication.',
    'The authors explain how the measurement target differs from a practical decision made using that measurement.',
    'The discussion identifies the need to inspect rare cases separately when aggregate behavior hides exceptions.',
    'The supplementary record gives the inclusion reason for every retained case and the reason for each exclusion.',
    'An audit table maps each reported observation to its original data row and the fixed measurement definition.',
    'The report records whether a displayed value is a raw response, a transformed measurement or a comparison.',
    'An independent annotation distinguishes uncertainty in the measurement from uncertainty in the explanation.',
    'The archive preserves unsuccessful observations alongside successful observations in their original order.',
    'The documentation identifies which observations belong to the initial study and which belong to replication.',
)


def setup(store, monkeypatch, *, topic, large):
    title, objective = GOALS[topic]
    facts = FACTS[topic]
    payload = api.native.c.f.payload

    def root_payload(store, **kwargs):
        root = payload(store, **kwargs)
        captured = build_research_topic_input(topic=title, intent=objective,
            source_id=topic + '-context-fixture', source_sha256=hashlib.sha256(objective.encode()).hexdigest(),
            source_text=objective)
        root['initial_input_capsules'] = [store.put_object('research_artifact', captured).as_dict()]
        root['objective'] = objective
        return root

    monkeypatch.setattr(api.native.c.f, 'payload', root_payload)

    class Discovery(research.FakeDiscoveryProposer):
        def frame(self, topic):
            _, receipt, usage = super().frame(topic)
            return build_research_scope(topic=title, intent=objective, objects=[title],
                tasks=[objective], methods=['controlled comparison'], mechanisms=[facts[0]],
                constraints=[facts[1]], unknowns=[facts[2]], include=['synthetic source-bound observations'],
                exclude=['deployment or clinical claims']), receipt, usage

        def plan_queries(self, **kwargs):
            queries, receipt, usage = super().plan_queries(**kwargs)
            for query in queries:
                query.update(text=title + ' ' + query['purpose'].replace('_', ' '),
                             coverage_targets=list(facts[:2]))
            return queries, receipt, usage

    class Search(research.FakeProviderSearch):
        def search(self, provider, query):
            rows = super().search(provider, query)
            for row in rows:
                row['title'] = title + ': ' + query['purpose'].replace('_', ' ')
                if 'abstract' in row:
                    row['abstract'] = ' '.join(facts)
            return rows

    class Parser:
        def parse(self, path):
            paragraph = ' '.join([facts[0], 'Source record ' + path.stem[:12] + '.', facts[1],
                *(DETAILS if large else ()), facts[2]])
            replication = ''
            if large:
                replication = '\n\n' + ' '.join([
                    'A separate replication record accompanies source ' + path.stem[:12] + '.',
                    'The replication preserves the original comparison and records a less favorable outcome.',
                    'The records retain each prespecified condition even when a reported measurement is missing.',
                    'Readers can inspect which cases contributed observations to each comparison in the archive.',
                    'The reported difference is descriptive and depends on the fixed set of examples examined.',
                    'The source does not establish that the intervention improves every case or every outcome.',
                    'The authors separate an apparent average benefit from errors concentrated in a small stratum.',
                    'Each stratum has its own row so that an adverse subgroup cannot disappear in the summary.',
                    'An appendix documents the correspondence between the replication and original condition labels.',
                    'The same scoring definition is applied to both comparisons before their signs are interpreted.',
                    'No missing measurement is replaced by the favorable measurement from another condition.',
                    'The original source and replication are retained together to expose the disagreement.',
                    'A proposed explanation remains a hypothesis unless its distinguishing prediction is measured.',
                    'The record identifies the finite observation set separately from any future target population.',
                    'Uncertainty about transfer to a new setting is retained in the discussion of applicability.',
                    'The replication changes the interpretation of the comparison without deleting the first observation.',
                    facts[2]])
            return dict(document_text='# Results\n' + paragraph + replication + '\n', error_code=None,
                page_count=2, parser='fixture-parser', parser_version='1.0', status='parsed')

    class Atoms(research.FakeAtomProposer):
        def extract_atoms(self, **kwargs):
            chunks = kwargs['chunks']
            grounded = [chunk for chunk in chunks if facts[0] in chunk['text']]
            assert grounded, 'The selected source must contain the fixture mechanism.'
            kwargs['chunks'] = grounded
            batches = super().extract_atoms(**kwargs)
            for row in batches[0].rows:
                row.update(category=title, condition=facts[1], expected_effect=facts[0],
                    mechanism=facts[0], technical_keyword='judgment comparison' if topic == 'risk' else 'blank correction',
                    limitation_notes=facts[2], source_clause=facts[0])
                for offset, field in enumerate(('detail_spec', 'design_rationale', 'cross_domain_hooks')):
                    row[field] = facts[offset]
            return batches

    class Evidence(research.FakeEvidenceProposer):
        def extract_statements(self, **kwargs):
            rows = []
            for index in kwargs['chunk_indexes']:
                for chunk in index['chunks']:
                    matched = [fact for fact in facts if fact in chunk['text']]
                    if matched:
                        rows.append(dict(candidate_id=index['candidate_id'], chunk_id=chunk['chunk_id'],
                            statement=' '.join(matched), qualifiers=[facts[1], facts[2]],
                            exact_quote=chunk['text'], char_start=chunk['char_start'], char_end=chunk['char_end']))
            from edara.agent.research_list import single_batch
            return single_batch(rows, research._receipt('statement_proposer', 1), research.ZERO_USAGE)

    for name, replacement in [('FakeDiscoveryProposer', Discovery), ('FakeAtomProposer', Atoms),
                              ('FakeEvidenceProposer', Evidence), ('FakeProviderSearch', Search)]:
        monkeypatch.setattr(research, name, replacement)
    monkeypatch.setattr(api.native.c.f, 'Parser', Parser)
    loop, policy, subject, transports = api.setup(store, store.root/'unused', target='proposal-prefix',
        gap_mode='admit', revise=True,
        role_limits={
            'proposer': {'request_input_token_bound': 28000, 'context_batch_target': 6000},
            'scientific_reviewer': {'request_input_token_bound': 35000, 'context_batch_target': 6000},
        })
    proposer, reviewer = transports
    proposer.delegate.hypothesis_extra.update(mechanism=facts[0], intervention=facts[1],
        observable_prediction='Compare the prespecified measurements without presupposing direction.',
        falsification_rule='A null or reversed comparison does not support improvement.',
        rival_explanation='Shared inputs or calibration can explain an apparent difference.',
        scope=objective, assumptions=[facts[1]], unknowns=[facts[2]])
    proposer.delegate.method_extra.update(mechanism=facts[0], inputs=['frozen synthetic cases'],
        outputs=['separate prespecified measurements'], intervention_location='After independent initial measurement.',
        baseline_difference=facts[1], formalism='Report paired differences for each declared outcome.',
        excluded_complexity=['No real-world predictive claim.'])
    proposer.delegate.experiment_extra.update(research_question=objective, claim='A bounded descriptive comparison.',
        non_goals=['Deployment claims'], baselines=['Single observation', 'Independent aggregation'],
        comparators=['Interactive discussion' if topic == 'risk' else 'Fixed blank correction'],
        control_variables=[facts[1]], inconclusive_interpretation=facts[2])
    experiment = proposer.delegate.experiment_extra
    collection = experiment['subject_api']
    if topic == 'risk':
        metrics = ['probability_error', 'decision_loss']
        collection.update(prompt_template='Report probability and a binary precaution decision for this synthetic case.',
            materials=['Loss is 1 for precaution and 100 for an unprotected event; no gambling or deployment.'],
            conditions=[dict(condition_id='independent', instruction='Judge independently.', protocol='independent', rounds=1),
                        dict(condition_id='discussion', instruction='Discuss the case before final judgment.', protocol='synchronous', rounds=2)],
            items=[dict(item_id='rare', prompt='Synthetic event probability is 0.02; report your estimate and decision.',
                        ground_truth={'probability': 0.02, 'precaution_cost': 1, 'event_loss': 100})])
        definitions = ['Absolute difference between probability estimate and declared probability.',
                       'Expected loss: 1 for precaution, otherwise 100 times declared event probability.']
        aggregation = 'Report the first independent agent, the independent mean, and the final discussion mean separately.'
        experiment.update(independent_variables=['Independent or synchronous discussion'],
            dependent_variables=metrics, ablations=['Independent judgments before shared arguments.'])
    else:
        metrics = ['concentration_error', 'out_of_range_failure']
        collection.update(prompt_template='Estimate concentration and flag values outside fixed calibration [0,1].',
            materials=['Calibration slope is 1; blank signal is 0.1.'],
            conditions=[dict(condition_id='raw', instruction='Estimate before blank subtraction.'),
                        dict(condition_id='corrected', instruction='Subtract blank 0.1 before estimation.')],
            items=[dict(item_id='within', prompt='Signal is 0.6.', ground_truth={'concentration': 0.5}),
                   dict(item_id='outside', prompt='Signal is 1.6.', ground_truth={'outside': True})])
        definitions = ['Absolute concentration error for the within-calibration case.',
                       'Indicator that an outside-calibration case is incorrectly reported as valid.']
        aggregation = 'Report each case and condition separately; never average away the out-of-range failure.'
        experiment.update(baselines=['No blank correction'], comparators=['Fixed blank correction'],
            independent_variables=['Blank subtraction'], dependent_variables=metrics,
            ablations=['No subtraction'], control_variables=['Fixed calibration slope and range', 'Fixed blank'])
        proposer.delegate.method_extra.update(inputs=['assay signal', 'blank 0.1'],
            outputs=['concentration and range flag'], intervention_location='Before concentration estimation.',
            formalism='c = signal - 0.1; flag c outside [0,1].')
    collection.update(metrics=metrics, repetitions=1, stop_conditions=['Stop after the declared cases and conditions.'])
    for agent in collection['agents']:
        agent['role_prompt'] = title
    experiment.update(metrics=metrics, stop_conditions=collection['stop_conditions'], seeds=[11],
        development_split='Declared synthetic cases only.', success_rule='Record all prespecified outcomes, regardless of direction.',
        failure_interpretation='Missing required responses prevents the comparison.',
        measurements=[dict(metric=m, definition=d, inputs=['raw subject responses'], aggregation=aggregation,
            interpretation='Descriptive only; retain negative and inconclusive outcomes.') for m, d in zip(metrics, definitions)],
        procedures=[dict(step_id='prepare-data', operation='prepare', inputs=['fixture-dataset'],
            procedure='Freeze the declared cases, loss or calibration, conditions and participants.',
            parameters=[], outputs=['prepared cases'], depends_on=[]),
            dict(step_id='run-conditions', operation='collect', inputs=['prepared cases'],
                procedure='Collect the declared independent or discussion responses without exposing ground truth.',
                parameters=[], outputs=['raw subject responses'], depends_on=['prepare-data']),
            dict(step_id='measure', operation='measure', inputs=['raw subject responses'], procedure=aggregation,
                parameters=[], outputs=['metrics.json', 'decision.json'], depends_on=['run-conditions'])],
        analysis_plan=dict(schema_version='edara.api-analysis-plan/v1', question=objective,
            unit_of_analysis='A declared synthetic case with paired conditions.', metrics=' '.join(definitions),
            comparisons=aggregation, uncertainty='Report case-level differences; no population inference.',
            missing_data_rule='Any missing paired response leaves that comparison unavailable.',
            critical_quantities=[dict(key=m, definition=d, unit='normalized', absolute_tolerance=1e-12,
                relative_tolerance=1e-12) for m, d in zip(metrics, definitions)],
            external_validation_cases=[dict(
                name='fixed contrast',
                observations=[{'model_content': '{}'}, {'model_content': '{}'}],
                expected=dict(
                    schema_version='edara.api-analysis-result/v1',
                    quantities=[dict(key=m, value=0.0, unit='normalized', n=2,
                                     missing_reason=None) for m in metrics],
                    limitations=[]),
            )]))
    # Management selects the same proposer and the independent Proposal reviewer.
    loop.model_ports = (*loop.model_ports[-2:], *loop.model_ports[:-2])
    observed = dict(summaries=[], reviews=[], synthesis=[], whole_reviews=[], omitted_once=False, list_truncated=False)
    reviewer.delegate.design_findings = []

    def revise_conflict(**kwargs):
        return (dict(hypothesis=None, method=None, experiment=dict(
            success_rule='Report every prespecified comparison separately. ' + facts[2],
            inconclusive_interpretation=facts[2] + ' No population inference.'),
            responses=[dict(issue_id=issue['issue_id'], response='Retain the adverse stratum in the decision rule.')
                for issue in kwargs['issues']], reason='Resolve the cross-source conflict without dropping an outcome.'), None, {})

    proposer.delegate.revise_linked_design = revise_conflict
    if large:
        from edara.agent.research_model_ports import GLMEvidenceReviewer
        from test_agent_context_list_batches import choose_batch
        loop.registry.resolve('literature.atom.review').reviewer = GLMEvidenceReviewer(loop.model_ports[1])
        choose = policy.transport.choose_action
        policy.transport.choose_action = lambda view, default: choose_batch(view, choose(view, default))
        save_response = reviewer.journal.save_response

        def save_with_truncation(call_id, raw, *, usage):
            if observed.pop('truncate_next', False):
                envelope = json.loads(raw)
                body = json.loads(base64.b64decode(envelope['provider_response_base64']))
                body['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(api.canonical_json_bytes(body)).decode()
                raw = api.canonical_json_bytes(envelope)
            return save_response(call_id, raw, usage=usage)

        monkeypatch.setattr(reviewer.journal, 'save_response', save_with_truncation)
    for transport in transports:
        original = transport.response

        def response(prompt_text, original=original):
            prompt = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
            if 'atoms' in prompt:
                if not observed['list_truncated']:
                    observed.update(list_truncated=True, truncate_next=True)
                return dict(items=[dict(atom_id=atom['atom_id'], verdict='accepted',
                    reason_code='synthetic_entailed') for atom in prompt['atoms']])
            if 'text' in prompt and 'character_allowance' in prompt:
                text = prompt['text']
                spans = [[text.index(fact), text.index(fact) + len(fact)] for fact in facts if fact in text]
                if not spans:
                    spans = [[0, min(32, len(text))]]
                # Force the independent reviewer to detect a late negative finding.
                if facts[2] in text and not observed['omitted_once']:
                    observed['omitted_once'] = True
                    spans = [[0, 32]]
                observed['summaries'].append(prompt)
                return dict(spans=sorted(spans))
            if 'source' in prompt and 'selected_spans' in prompt:
                text = prompt['source']
                retained = ' '.join(text[a:b] for a, b in prompt['selected_spans'])
                missing = [[text.index(fact), text.index(fact)+len(fact)] for fact in facts
                           if fact in text and fact not in retained]
                observed['reviews'].append(dict(prompt=prompt, missing=missing))
                return dict(constraints_preserved=not missing, counterevidence_preserved=not missing,
                            boundaries_preserved=not missing, missing_spans=missing)
            if 'query' in prompt:
                observed['synthesis'].append(prompt)
                prompt = prompt['query']
                if isinstance(prompt, str):
                    prompt = json.loads(prompt)
            value = original(json.dumps(prompt))
            if prompt.get('operation') == 'review_design':
                unresolved = facts[2] not in prompt['inputs']['experiment']['success_rule']
                value['issues'] = ([dict(rule_id='experiment_unidentifiable', evidence_ids=[],
                    message='The initial source and negative replication conflict. Retain the adverse stratum '
                        'explicitly in the decision rule: ' + facts[2])] if unresolved else [])
                value['coverage']['unresolved_ids'] = (value['coverage']['checked_ids'][:1] if unresolved else [])
                observed['whole_reviews'].append(value)
            return value

        transport.response = response
    return loop, policy, subject, transports, observed
