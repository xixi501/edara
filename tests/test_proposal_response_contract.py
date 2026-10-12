"""Shared response rules exercise real consumers with synthetic source material."""
from copy import deepcopy
import json

import pytest

from edara.agent import proposal_contracts as pc, proposal_delivery as delivery, proposal_rubrics as rubrics
from edara.agent.proposal_response_contract import describe_response, diagnose_response
from edara.agent.proposal_response_protocol import VERSION, normalize_response
from edara.agent.proposal_condition_runtime import COMPARISON_FIELDS
from edara.agent.proposal_model_ports import ProposalModelProposer, ProposalModelReviewer
from edara.agent.output_feedback import ModelOutputError
from test_proposal_conditions import bundle, comparison_fields
from test_proposal_delivery import selected_materials, plan_for
from test_proposal_rubrics import rows
from test_condition_aware_runtime import Model, CONFIG
from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY


def comparison():
    anchor, view, candidates = bundle()
    value = {key: value for key, value in comparison_fields(anchor, view, candidates).items() if key in COMPARISON_FIELDS}
    return value, dict(anchor=anchor, evidence_view=view, candidates=candidates)


def author(payload, pointer):
    alignment = rows()
    for row in alignment:
        row['paths'] = [pointer]
    return dict(payload=deepcopy(payload), alignment=alignment)


def design_inputs():
    anchor, view, candidates, comparison, candidate, method = selected_materials()
    return dict(candidate=candidate, evidence_view=view, comparison=comparison, method=method)


def test_comparison_reports_multiple_independent_structure_and_source_errors():
    value, inputs = comparison()
    value['assessments'][0]['candidate_sha256'] = 'f' * 64
    first = value['assessments'][0]['checks'][0]
    first.update(verification=None, evidence_ids=['evidence-foreign'])
    second = value['assessments'][1]['checks'][0]
    second.update(resolution='scope_restricted', resolution_basis=dict(field='claim', quote='Invented resolution'))
    value['rationale'] = []
    diagnostic = diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration())
    codes = {issue['code'] for issue in diagnostic['issues']}
    assert {'type', 'source_hash', 'source_membership', 'source_omission', 'resolution_source'} <= codes
    assert diagnostic['not_checked']
    assert first['verification'] is None


def test_complete_comparison_and_explicit_normalization_use_real_source_gate():
    value, inputs = comparison()
    for assessment in value['assessments']:
        assessment['checks'][0].update(status='supported', verification=None)
    raw = deepcopy(value)
    assert diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration())['issues']
    converted, changes = normalize_response('compare_hypotheses', value)
    report = diagnose_response('compare_hypotheses', converted, inputs=inputs, rubrics=rubrics.configuration())
    assert not report['issues'] and not report['not_checked']
    assert len(changes) == 2 and value == raw
    value['assessments'][0]['checks'][0]['status'] = 'unknown'
    converted, changes = normalize_response('compare_hypotheses', value)
    assert len(changes) == 1
    assert diagnose_response('compare_hypotheses', converted, inputs=inputs, rubrics=rubrics.configuration())['issues']


def test_alignment_payload_pointers_claims_and_sources_are_all_checked():
    inputs = design_inputs()
    fields = {'mechanism', 'intervention_location', 'baseline_difference', 'formalism', 'inputs', 'outputs', 'excluded_complexity'}
    value = author({k: v for k, v in inputs['method'].items() if k in fields}, '/mechanism')
    assert not diagnose_response('design_method', value, inputs=inputs, rubrics=rubrics.configuration())['issues']
    value['alignment'][0]['paths'] = ['/payload/mechanism', '/missing']
    value['alignment'][1]['evidence_ids'] = ['evidence-outside']
    value['alignment'][0]['claims'] = [dict(path='/missing', conditions='Finite conditions', extrapolation='Unmeasured')]
    report = diagnose_response('design_method', value, inputs=inputs, rubrics=rubrics.configuration())
    assert len(report['issues']) == 5
    assert {'payload_pointer', 'source_membership', 'claim_criterion'} <= {x['code'] for x in report['issues']}


@pytest.mark.parametrize('schema, limit', [(pc.METHOD_DESIGN_SCHEMA, pc.TEXT_LIMIT),
                                         (pc.METHOD_DOCUMENT_SCHEMA, pc.METHOD_DOCUMENT_LIMIT)])
def test_method_prompt_limits_and_consumer_share_target_schema(schema, limit):
    inputs = design_inputs()
    desc = describe_response('design_method', inputs=inputs, rubrics=rubrics.configuration(), method_schema=schema)
    shape = desc['output_schema']['properties']['payload']['properties']
    assert shape['mechanism']['maxLength'] == limit
    assert shape['formalism']['maxLength'] == pc.METHOD_DOCUMENT_LIMIT
    assert shape['inputs']['maxItems'] == pc.TEXT_LIST_LIMIT
    assert shape['excluded_complexity']['minItems'] == 0
    payload = {key: deepcopy(inputs['method'][key]) for key in shape}
    payload['mechanism'] = 'x' * (limit + 1)
    report = diagnose_response('design_method', author(payload, '/mechanism'), inputs=inputs,
                               rubrics=rubrics.configuration(), method_schema=schema)
    assert any(row['path'] == '/payload/mechanism' for row in report['issues'])


def test_plan_full_envelope_and_condition_coverage():
    inputs = design_inputs()
    plan = plan_for(inputs['candidate'], inputs['method'], inputs['evidence_view'])
    value = author({key: plan[key] for key in delivery.PAYLOAD_FIELDS}, '/research_question')
    assert not diagnose_response('design_research_plan', value, inputs=inputs, rubrics=rubrics.configuration())['issues']
    value['payload']['condition_tests'][0]['use_id'] = 'wrong-use'
    value['payload']['metrics'] = []
    report = diagnose_response('design_research_plan', value, inputs=inputs, rubrics=rubrics.configuration())
    assert {'condition_coverage', 'count'} <= {row['code'] for row in report['issues']}


def test_reviewer_coverage_and_source_failures_remain_separate():
    inputs = design_inputs()
    inputs['experiment'] = plan_for(inputs['candidate'], inputs['method'], inputs['evidence_view'])
    coverage = [dict(item_id='goal-one')]
    value = dict(issues=[], coverage=dict(checked_ids=['goal-one'], unresolved_ids=[]))
    assert not diagnose_response('review_research_proposal', value, inputs=inputs,
                                 rubrics=rubrics.configuration(), coverage_manifest=coverage)['issues']
    value['coverage']['unresolved_ids'] = ['goal-one']
    report = diagnose_response('review_research_proposal', value, inputs=inputs,
                               rubrics=rubrics.configuration(), coverage_manifest=coverage)
    assert report['issues'][0]['code'] == 'unresolved_coverage'
    value['issues'] = [dict(rule_id=next(iter(pc.PROPOSAL_REVIEW_RULES)), evidence_ids=['outside'], message='Concrete concern')]
    assert any(row['code'] == 'source_membership' for row in diagnose_response('review_research_proposal', value,
        inputs=inputs, rubrics=rubrics.configuration(), coverage_manifest=coverage)['issues'])


def test_new_prompt_is_explicit_and_old_adapter_without_hook_keeps_old_contract():
    value, inputs = comparison()
    old_model = Model(REVIEWER_IDENTITY, value)
    old_port = ProposalModelReviewer(old_model, REVIEWER_IDENTITY, rubrics=rubrics.configuration(), condition_aware_proposal=CONFIG)
    old_port.compare_hypotheses(**inputs)
    old_request = deepcopy(old_model.calls[-1])
    assert 'response_contract' not in old_request
    new_model = Model(REVIEWER_IDENTITY, value)
    new_model.proposal_response_contract_enabled = lambda: True
    new_port = ProposalModelReviewer(new_model, REVIEWER_IDENTITY, rubrics=rubrics.configuration(), condition_aware_proposal=CONFIG)
    new_port.compare_hypotheses(**inputs)
    request = new_model.calls[-1]
    assert request['response_contract']['schema_version'] == VERSION
    assert request['output_contract'] == dict(response_contract=VERSION, path='/response_contract/output_schema')
    assert request['inputs'] == old_request['inputs']
    old_port.compare_hypotheses(**inputs)
    assert old_model.calls[-1] == old_request
    new_model.answer['assessments'][0]['checks'][0]['verification'] = None
    with pytest.raises(ModelOutputError) as exc:
        new_port.compare_hypotheses(**inputs)
    assert any('/verification' in key for key in exc.value.errors)


def test_four_stage_native_journal_delivery_and_replay_with_explicit_contract(tmp_path, monkeypatch):
    from edara.agent.model_transport import NativeResearchJSONModel
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    from edara.agent import resume_state
    original = resume_state.ensure_implementation_binding
    def enabled_binding(store, *, sources, **kwargs):
        return original(store, sources=dict(sources, **{'agent/proposal_response_protocol.py': 'b' * 64}), **kwargs)
    monkeypatch.setattr(resume_state, 'ensure_implementation_binding', enabled_binding)
    monkeypatch.setattr(NativeResearchJSONModel, 'proposal_response_contract_enabled', lambda _: True, raising=False)
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch)


@pytest.mark.parametrize('field', ['status', 'resolution', 'use_id', 'verification'])
@pytest.mark.parametrize('bad', [None, [], {}])
def test_malformed_nested_values_produce_diagnostics_not_checker_crashes(field, bad):
    value, inputs = comparison()
    value['assessments'][0]['checks'][0][field] = deepcopy(bad)
    report = diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration())
    assert report['issues']


def test_malformed_resolution_and_alignment_criterion_do_not_hide_other_errors():
    value, inputs = comparison()
    value['assessments'][0]['checks'][0].update(resolution='scope_restricted',
        resolution_basis=dict(field=[], quote='Unknown source'))
    assert diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration())['issues']
    inputs = design_inputs()
    fields = describe_response('design_method', inputs=inputs)['output_schema']['properties']
    value = author({key: inputs['method'][key] for key in fields}, '/mechanism')
    value['alignment'][0]['criterion_id'] = {}
    value['alignment'][0]['claims'] = [dict(path='/mechanism', conditions='Finite', extrapolation='Unknown')]
    assert diagnose_response('design_method', value, inputs=inputs, rubrics=rubrics.configuration())['issues']


def test_request_contract_is_source_bound_and_cannot_be_relaxed(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.proposal_response_contract import validate_request_contract
    from edara.agent.store_v2 import StateRef, StateStoreError
    value, inputs = comparison()
    source = SimpleNamespace(source_manifest={'package_sources': {'agent/proposal_response_protocol.py': 'a' * 64}})
    view = SimpleNamespace(at=lambda _: source)
    monkeypatch.setattr(delivery, 'enabled', lambda _: True)
    monkeypatch.setattr(rubrics, 'effective', lambda _: rubrics.configuration())
    monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda _, request: json.dumps(request))
    prepared = dict(invocation=dict(capability_id='proposal.hypothesis.select',
        source_state_ref=StateRef('test', 0, '0' * 64).as_dict()))
    contract = describe_response('compare_hypotheses', inputs=inputs, rubrics=rubrics.configuration())
    request = dict(operation='compare_hypotheses', inputs=inputs, response_contract=contract,
                   output_contract=dict(response_contract=VERSION, path='/response_contract/output_schema'))
    validate_request_contract(view, prepared, request)
    tampered = deepcopy(request)
    tampered['response_contract']['output_schema']['properties']['rationale']['maxLength'] *= 2
    with pytest.raises(StateStoreError, match='explicit response rules'):
        validate_request_contract(view, prepared, tampered)
    source.source_manifest = {'package_sources': {}}
    with pytest.raises(StateStoreError, match='Historical source'):
        validate_request_contract(view, prepared, request)
    request.pop('response_contract'); request.pop('output_contract')
    validate_request_contract(view, prepared, request)


def test_long_invalid_values_are_retained_once_not_copied_into_feedback():
    inputs = design_inputs()
    fields = describe_response('design_method', inputs=inputs)['output_schema']['properties']
    payload = {key: deepcopy(inputs['method'][key]) for key in fields}
    payload['formalism'] = 'scientific detail ' * 5000
    original = deepcopy(payload)
    diagnostic = diagnose_response('design_method', author(payload, '/formalism'), inputs=inputs,
                                   rubrics=rubrics.configuration())
    failure = next(row for row in diagnostic['issues'] if row['path'] == '/payload/formalism')
    assert len(failure['message']) < 1000
    assert '65536' in failure['message']
    assert payload == original
