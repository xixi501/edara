"""Offline shared-contract diagnostics and native attribution, with synthetic data."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from edara.agent import proposal_rubrics
from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS, build_comparison
from edara.agent.proposal_response_protocol import VERSION
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError
from evaluation import ai_idea_bench as bench
from evaluation import ai_idea_bench_judging as judging
from evaluation import proposal_response_diagnostics as diagnostic
from test_proposal_conditions import bundle, comparison_fields
from test_ai_idea_bench import packet, case


def saved_comparison(status='supported'):
    anchor, evidence, candidates = bundle()
    payload = {key: value for key, value in comparison_fields(anchor, evidence, candidates, status).items()
               if key in COMPARISON_FIELDS}
    return payload, dict(anchor=anchor, evidence_view=evidence, candidates=candidates), proposal_rubrics.configuration()


def test_shared_diagnostics_normalize_only_equivalent_supported_values():
    value, inputs, rubrics = saved_comparison()
    for assessment in value['assessments']:
        assessment['checks'][0]['verification'] = None
    saved = deepcopy(value)
    report = diagnostic.inspect_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics)
    assert value == saved
    assert len(report['normalization']['changes']) == 2
    assert report['raw_diagnostic']['issues'] and not report['diagnostic']['issues']
    assert report['delivery_status'] == 'unvalidated_saved_response'
    assert report['model_calls'] == 0 and report['quality_scores'] is None
    assert report['scientific_questions']['status'] == 'requires_model_review'
    from edara.agent.proposal_response_protocol import normalize_response
    normalized, _ = normalize_response('compare_hypotheses', value)
    native = build_comparison(normalized, anchor=inputs['anchor'], view=inputs['evidence_view'],
        candidates=inputs['candidates'], rubric_config=rubrics)
    assert native['selected_candidate_id'] == inputs['candidates']['candidates'][1]['candidate_id']


def test_multiple_errors_are_retained_and_unknown_is_never_auto_repaired():
    value, inputs, rubrics = saved_comparison()
    fixture = json.loads((Path(__file__).parents[1]/'evaluation/fixtures/proposal_responses/multiple_errors.json').read_bytes())
    for mutation in fixture['mutations']:
        target = value
        parts = mutation['path'].strip('/').split('/')
        for part in parts[:-1]:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[parts[-1]] = mutation['value']
    report = diagnostic.inspect_response(fixture['operation'], value, inputs=inputs, rubrics=rubrics)
    paths = {row['path'] for row in report['diagnostic']['issues']}
    assert any(path.endswith('/rationale') for path in paths)
    assert any(path.endswith('/assessments/1/checks/0/verification') for path in paths)
    assert len(report['normalization']['changes']) == 1
    assert report['normalization']['changes'][0]['path'] == '/assessments/0/checks/0/verification'
    assert sum(map(len, report['sections'].values())) == len(report['diagnostic']['issues'])
    assert 'hypothesis-outside-input' == value['selected_candidate_id']


def test_scientific_feedback_requires_permitted_source_not_answer_or_verdict():
    value, inputs, rubrics = saved_comparison()
    ref = ObjectRef('fixture', 'research_artifact', 'edara.synthetic/v1', 'a'*64, 1).as_dict()
    question = dict(question='Does the reported negative result rule out all variants, or only the tested setup?', source_refs=[ref])
    report = diagnostic.inspect_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics,
        questions=[question], allowed_refs=[ref])
    assert report['scientific_questions']['items'] == [question]
    assert report['diagnostic']['issues'] == []
    for invalid in (dict(question, source_refs=[]), dict(question, answer='Select the first candidate'),
                    dict(question, source_refs=[dict(ref, sha256='b'*64)])):
        with pytest.raises(StateStoreError):
            diagnostic.inspect_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics,
                questions=[invalid], allowed_refs=[ref])


class RecoveryView:
    def __init__(self):
        self.ref = ObjectRef('fixture', 'checkpoint_continuation', 'edara.checkpoint-continuation/v9', 'a'*64, 1)
        self.row = dict(schema_version='edara.checkpoint-continuation/v9', repair=dict(
            schema_version='edara.engineering-repair/v5', response_window=dict(
                schema_version='edara.proposal-response-delivery/v1', window_id='window-fixture',
                source_state_ref=dict(run_id='fixture', sequence=2, sha256='b'*64),
                source_call_id='saved-comparison', diagnostic_questions=[dict(question='Check a premise', source_refs=[])],
                assisted_development=True, max_stage_remedies=1)))

    def references(self, collection):
        return [('continuation-fixture', self.ref)] if collection == 'checkpoint_continuations' else []

    def version_sequence(self, collection, key):
        return 3

    def continuation_metadata(self, ref):
        assert ref == self.ref
        return deepcopy(self.row)


def test_native_recovery_attribution_is_exported_but_not_sent_to_judges(case, monkeypatch):
    p = packet()
    monkeypatch.setitem(sys.modules, 'edara.agent.proposal_delivery', SimpleNamespace(load_packet=lambda view: p))
    submission = bench.build_submission(RecoveryView())
    assert submission['schema_version'] == bench.SUBMISSION_V4
    context = submission['development_context']
    assert context['attribution'] == 'assisted_development' and context['autonomous_evaluation_claim'] is False
    assert context['response_recoveries'][0]['contract_version'] == VERSION
    assert context['response_recoveries'][0]['diagnostic_question_count'] == 1
    assert 'Check a premise' not in json.dumps(context)
    public, private = bench.prepare_case(case)
    for metric in judging.METRICS:
        prompt = json.dumps(judging.judge_messages(public, private, submission, metric))
        assert all(text not in prompt for text in ('assisted_development', 'INTERNAL_', 'open_issues', 'window-fixture'))
    assert submission['review_status'] == 'open_issues' and submission['experiment_status'] == 'not_run'


def test_attribution_cannot_be_fabricated_or_silently_omitted():
    view = RecoveryView()
    view.row['repair']['response_window']['assisted_development'] = False
    with pytest.raises(StateStoreError, match='assisted-development'):
        diagnostic.development_context(view)
    del view.row['repair']['response_window']
    with pytest.raises(StateStoreError, match='recovery attribution'):
        diagnostic.development_context(view)


def test_missing_delivery_retains_native_assistance_and_sends_no_scores(case, tmp_path, monkeypatch):
    from edara.agent.campaign_budget import CampaignLedger
    from test_ai_idea_bench_judging import setup
    config, sent, _ = setup(tmp_path, monkeypatch)
    def no_delivery(view):
        raise StateStoreError('Review not completed')
    monkeypatch.setattr(judging, 'build_submission', no_delivery)
    public, private = bench.prepare_case(case)
    with CampaignLedger(config['campaign'], scope_id=judging.SCOPE) as ledger:
        report = judging.evaluate(public, private, view=RecoveryView(), config=config, ledger=ledger, root=tmp_path/'evaluation')
    assert sent == [] and report['scored_calls'] == 0 and len(report['outcomes']) == 6
    assert report['development_context']['attribution'] == 'assisted_development'
    assert report['generation_status'] == 'no_verified_submission'
    assert all(row['status'] == 'not_sent' and 'score' not in row for row in report['outcomes'])


def test_response_diagnostic_cli_has_no_answer_input_and_protects_source(tmp_path, monkeypatch, capsys):
    from tools.ai_idea_bench import main
    source = tmp_path/'source'; source.mkdir()
    report = dict(operation='compare_hypotheses', normalization=dict(changes=[]),
        diagnostic=dict(issues=[]), not_checked=[], scientific_questions=dict(items=[]),
        delivery_status='unvalidated_saved_response')
    calls = []
    monkeypatch.setattr(diagnostic, 'capture_diagnostic', lambda *args, **kwargs: calls.append((args, kwargs)) or report)
    with pytest.raises(ValueError, match='outside'):
        main(['response-diagnose', '--source-run', str(source), '--call-id', 'saved', '--output', str(source/'report.json')])
    assert calls == []
    output = tmp_path/'inspection.json'
    main(['response-diagnose', '--source-run', str(source), '--call-id', 'saved', '--output', str(output)])
    assert json.loads(output.read_bytes()) == report and calls[0][1]['questions'] == []
    assert json.loads(capsys.readouterr().out)['model_calls'] == 0
    with pytest.raises(SystemExit):
        main(['response-diagnose', '--source-run', str(source), '--call-id', 'saved', '--output', str(output), '--answer', 'hidden.json'])


def test_saved_response_reads_only_its_own_bound_inputs_and_never_private_data(monkeypatch):
    from edara.agent import output_context, output_composition
    from edara.agent.proposal_contracts import _digest
    value, inputs, rubrics = saved_comparison()
    state = StateRef('fixture', 7, 'e'*64)
    request_ref = ObjectRef('fixture', 'model_request', 'edara.agent-model-request/v1', 'b'*64, 1)
    response_ref = ObjectRef('fixture', 'model_response', 'edara.agent-model-response-bytes/v1', 'c'*64, 1)
    request = dict(operation_id='saved:reviewer:0')
    body = dict(operation='compare_hypotheses', inputs=inputs, proposal_rubrics=rubrics)
    call = dict(phase='received', request_ref=request_ref.as_dict(), response_ref=response_ref.as_dict(),
                prepared_state_ref=state.as_dict())
    refs = { _digest(value): ObjectRef('fixture', 'research_artifact', value['schema_version'], _digest(value), 1)
             for value in inputs.values() }
    values = {ref.sha256: inputs[key] for key, value in inputs.items() for ref in [refs[_digest(value)]]}
    read = []
    class View:
        state_ref = state
        def get(self, collection, key):
            assert (collection, key) == ('model_calls', 'saved')
            return deepcopy(call)
        def at(self, source):
            assert source == state
            return self
        def reference(self, collection, key):
            assert collection == 'research_artifacts'
            return refs.get(key)
        def read_object(self, ref):
            read.append(ref)
            if ref == request_ref:
                return request
            assert ref.sha256 in values, 'Unexpected read outside permitted inputs'
            return deepcopy(values[ref.sha256])
    monkeypatch.setattr(output_context, 'scientific_prompt', lambda view, req: json.dumps(body))
    monkeypatch.setattr(output_composition, 'raw_content', lambda view, call_id: json.dumps(value))
    context = diagnostic.saved_context(View(), 'saved')
    report = diagnostic.inspect_response(**context)
    assert report['diagnostic']['issues'] == [] and report['not_checked'] == []
    assert report['binding']['original_response_contract'] is None
    assert report['binding']['diagnostic_contract'] == VERSION
    assert len(read) == 1 + len(inputs)
    assert report['delivery_status'] == 'unvalidated_saved_response'


def test_request_contract_export_is_bound_to_the_native_recovery_window(monkeypatch):
    from edara.agent import output_context
    view = RecoveryView()
    original_refs = view.references
    call_ref = ObjectRef('fixture', 'model_call', 'edara.agent-model-call/v1', 'c'*64, 1)
    request_ref = ObjectRef('fixture', 'model_request', 'edara.agent-model-request/v1', 'd'*64, 1)
    call = dict(phase='received', prepared_state_ref=dict(sequence=4), request_ref=request_ref.as_dict())
    view.references = lambda collection: [('new-compare', call_ref)] if collection == 'model_calls' else original_refs(collection)
    view.read_object = lambda ref: deepcopy(call) if ref == call_ref else dict(operation_id='new:reviewer:0')
    body = dict(response_contract=dict(schema_version=VERSION, operation='compare_hypotheses'),
                response_delivery=dict(schema_version='edara.proposal-response-delivery/v1',
                    window_id='window-fixture', stage='comparison'),
                inputs=dict(private_marker='Never copied to attribution'))
    monkeypatch.setattr(output_context, 'scientific_prompt', lambda *args: json.dumps(body))
    context = diagnostic.development_context(view)
    assert len(context['request_contracts']) == 1
    assert context['request_contracts'][0]['request_ref'] == request_ref.as_dict()
    assert 'Never copied' not in json.dumps(context)
    body['response_contract']['schema_version'] = 'unrecognized'
    with pytest.raises(StateStoreError, match='explicit contract'):
        diagnostic.development_context(view)


@pytest.mark.parametrize('delivery_version', ['edara.proposal-response-delivery/v1',
                                             'edara.proposal-response-delivery/v2',
                                             'edara.proposal-response-delivery/v3'])
def test_truncated_delivery_export_uses_shared_classifier_without_exposing_reasoning(delivery_version, monkeypatch):
    import base64
    from edara.agent import output_context
    from edara.agent.model_transport import DELIVERY_SCHEMA
    from edara.agent.proposal_response_protocol import make_response_task
    view = RecoveryView()
    refs = view.references
    call_ref = ObjectRef('fixture', 'model_call', 'edara.agent-model-call/v1', 'c'*64, 1)
    request_ref = ObjectRef('fixture', 'model_request', 'edara.agent-model-request/v1', 'd'*64, 1)
    response_ref = ObjectRef('fixture', 'model_response', 'edara.agent-model-response-bytes/v1', 'e'*64, 1)
    view.row['repair']['response_window']['schema_version'] = delivery_version
    task = make_response_task(package_id='1'*64, task_id='h1', attempt=1,
        hypothesis_set_sha256='2'*64, candidate_sha256='3'*64)
    body = dict(response_contract=dict(schema_version=VERSION, operation='compare_hypotheses'),
        response_delivery=dict(schema_version=delivery_version, window_id='window-fixture', stage='comparison'),
        response_task=task, response_attempt=dict(kind='expand_output', source_call_id='prior-call',
            diagnostic_paths=[], previous_output_limit=11))
    call = dict(phase='received', prepared_state_ref=dict(sequence=4), request_ref=request_ref.as_dict(),
        response_ref=response_ref.as_dict(), usage=dict(input_tokens=7, output_tokens=11, total_tokens=18))
    request = dict(operation_id='prepared:reviewer:0', model_identity=dict(model_id='fixture-model'))
    raw = dict(model='fixture-model', choices=[dict(finish_reason='length',
        message=dict(content='', reasoning_content='private reasoning never exported'))],
        usage=dict(prompt_tokens=7, completion_tokens=11, total_tokens=18,
                   completion_tokens_details=dict(reasoning_tokens=11)))
    envelope = dict(schema_version=DELIVERY_SCHEMA,
        provider_response_base64=base64.b64encode(json.dumps(raw).encode()).decode(), budget_attempt=None)
    view.references = lambda collection: [('truncated', call_ref)] if collection == 'model_calls' else refs(collection)
    view.read_object = lambda ref: deepcopy(call if ref == call_ref else request)
    blobs_read = []
    def read_blob(ref):
        assert ref == response_ref
        blobs_read.append(ref)
        return json.dumps(envelope).encode()
    view.read_blob = read_blob
    monkeypatch.setattr(output_context, 'scientific_prompt', lambda *args: json.dumps(body))
    result = diagnostic.development_context(view)
    item = result['request_contracts'][0]
    assert item['response_delivery']['schema_version'] == delivery_version
    assert item['response_task'] == task and item['response_attempt'] == body['response_attempt']
    assert item['provider_delivery'] == dict(kind='reasoning_only_truncated', reasoning_tokens=11,
                                           response_ref=response_ref.as_dict())
    assert blobs_read == [response_ref] and 'private reasoning' not in json.dumps(result)
    assert result['autonomous_evaluation_claim'] is False
    body['response_task']['candidate_sha256'] = 'invalid'
    with pytest.raises(StateStoreError, match='task binding'):
        diagnostic.development_context(view)


def test_unresolved_dispatch_export_is_not_a_completed_scientific_response(monkeypatch):
    from edara.agent import output_context
    view = RecoveryView()
    refs = view.references
    call_ref = ObjectRef('fixture', 'model_call', 'edara.agent-model-call/v1', 'c'*64, 1)
    request_ref = ObjectRef('fixture', 'model_request', 'edara.agent-model-request/v1', 'd'*64, 1)
    call = dict(phase='dispatched', prepared_state_ref=dict(sequence=4), request_ref=request_ref.as_dict(),
                response_ref=None, usage=None)
    body = dict(response_contract=dict(schema_version=VERSION, operation='compare_hypotheses'),
        response_delivery=dict(schema_version='edara.proposal-response-delivery/v2',
                               window_id='window-fixture', stage='comparison'))
    view.references = lambda collection: [('uncertain', call_ref)] if collection == 'model_calls' else refs(collection)
    view.read_object = lambda ref: deepcopy(call if ref == call_ref else dict(operation_id='prepared:reviewer:0'))
    monkeypatch.setattr(output_context, 'scientific_prompt', lambda *args: json.dumps(body))
    row = diagnostic.development_context(view)['request_contracts'][0]
    assert row['provider_delivery'] == dict(kind='send_uncertain', reasoning_tokens=None)
    assert 'response_ref' not in row['provider_delivery']


def test_fixed_candidate_diagnostic_consumes_the_runtime_task_contract():
    from edara.agent.proposal_conditions import comparison_package_id
    from edara.agent.proposal_contracts import _digest
    from edara.agent.proposal_response_protocol import make_response_task
    value, inputs, rubrics = saved_comparison()
    task = make_response_task(package_id=comparison_package_id(**inputs, rubrics=rubrics['specification']),
        task_id='h1', attempt=0, hypothesis_set_sha256=_digest(inputs['candidates']),
        candidate_sha256=_digest(inputs['candidates']['candidates'][0]))
    partial = dict(assessments=[value['assessments'][0]])
    report = diagnostic.inspect_response('compare_hypotheses', partial, inputs=inputs, rubrics=rubrics,
        response_task=task)
    assert report['diagnostic']['issues'] == [] and report['not_checked'] == []
    assert report['delivery_status'] == 'unvalidated_saved_response' and report['quality_scores'] is None
    wrong = dict(assessments=[value['assessments'][1]])
    report = diagnostic.inspect_response('compare_hypotheses', wrong, inputs=inputs, rubrics=rubrics,
        response_task=task)
    assert report['diagnostic']['issues']


def test_capacity_takeover_export_preserves_window_and_explicit_profile(monkeypatch):
    from edara.agent.engineering_repair import CAPACITY_REPAIR
    from test_maximum_capacity_config import configured
    view = RecoveryView()
    window = deepcopy(view.row['repair']['response_window'])
    profile = configured()['model_capacity']
    transition = dict(profile=profile, profile_sha256=diagnostic.digest(profile),
        window_id=window['window_id'], source_calls=[{'call_id': 'old-prepared'}])
    view.row['repair'].update(schema_version=CAPACITY_REPAIR, capacity_transition=transition)
    report = diagnostic.development_context(view)
    record = report['response_recoveries'][0]
    assert record['window_id'] == window['window_id']
    assert record['capacity_transition'] == transition
    assert record['assisted_development'] is True
    record['capacity_transition']['source_calls'].clear()
    assert view.row['repair']['capacity_transition']['source_calls']
    assert 'request_contracts' in report and report['autonomous_evaluation_claim'] is False


def test_capacity_binding_uses_runtime_validator_and_keeps_legacy_absence(monkeypatch):
    from edara.agent import model_capacity
    value = {'schema_version': model_capacity.DECISION_SCHEMA, 'frozen': 'shared-validator'}
    seen = []
    monkeypatch.setattr(model_capacity, 'validate_capacity_decision', lambda item: seen.append(item) or item)
    binding = diagnostic._capacity_binding({'capacity_decision': value})
    assert seen == [value] and binding == {'capacity_decision': value}
    binding['capacity_decision']['frozen'] = 'copy'
    assert value['frozen'] == 'shared-validator'
    assert diagnostic._capacity_binding({}) == {}
