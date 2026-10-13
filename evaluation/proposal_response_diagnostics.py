"""Offline inspection of saved Proposal responses, never a submission or a Judge.

This module has no target-answer input, provider, credential lookup or dispatch.
The runtime owns response rules; diagnostics are not a second contract engine.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from edara.agent.proposal_response_protocol import (
    VERSION, NORMALIZATION, STAGES, DELIVERY, DELIVERY_V2, DELIVERY_V3,
    classify_delivery, normalize_response, validate_response_task,
)
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, digest

REPORT = 'edara.proposal-response-inspection/v1'
CONTEXT = 'edara.ai-idea-bench-development-context/v1'


def _questions(value, allowed_refs):
    """Questions are operator feedback, not labels or accepted scientific facts."""
    if not isinstance(value, list):
        raise StateStoreError('Scientific diagnostic questions must be a list.')
    allowed = {digest(ref) for ref in allowed_refs}
    for row in value:
        if (not isinstance(row, dict) or set(row) != {'question', 'source_refs'}
                or not isinstance(row['question'], str) or not row['question'].strip()
                or not isinstance(row['source_refs'], list) or not row['source_refs']):
            raise StateStoreError('Each scientific question needs text and bound permitted sources.')
        if any(digest(ObjectRef.parse(ref).as_dict()) not in allowed for ref in row['source_refs']):
            raise StateStoreError('Scientific question refers outside the saved permitted inputs.')
    return deepcopy(value)


def inspect_response(operation, value, *, inputs, rubrics=None, coverage_manifest=None,
                     method_schema=None, response_task=None, assessment_records=None,
                     binding=None, questions=(), allowed_refs=()):
    """Use the common runtime rules before and after an auditable normalization."""
    from edara.agent.proposal_response_contract import diagnose_response
    if operation not in STAGES:
        raise StateStoreError('Only the four Proposal delivery operations can be diagnosed.')
    options = dict(inputs=inputs, rubrics=rubrics, coverage_manifest=coverage_manifest,
                   method_schema=method_schema)
    if response_task is not None:
        options['response_task'] = response_task
    if assessment_records is not None:
        options['assessment_records'] = assessment_records
    original = deepcopy(value)
    raw = diagnose_response(operation, original, **options)
    normalized, changes = normalize_response(operation, original)
    diagnosed = diagnose_response(operation, normalized, **options)
    issues = diagnosed['issues']
    # Preserve unknown kinds in the report rather than silently dropping a check.
    sections = {kind: [deepcopy(row) for row in issues if row['kind'] == kind]
                for kind in sorted({'structural', 'binding'} | {row['kind'] for row in issues})}
    return dict(schema_version=REPORT, operation=operation, contract_version=VERSION,
        binding=deepcopy(binding), raw_diagnostic=raw, diagnostic=diagnosed,
        normalization=dict(schema_version=NORMALIZATION, before_sha256=digest(original),
            after_sha256=digest(normalized), changes=changes),
        sections=sections, not_checked=deepcopy(diagnosed['not_checked']),
        scientific_questions=dict(status='requires_model_review',
            items=_questions(list(questions), allowed_refs),
            boundary='Questions to verify against permitted sources, not truth labels, Evidence, or a chosen winner.'),
        delivery_status='unvalidated_saved_response', quality_scores=None, model_calls=0,
        boundary='Structural and source diagnostics do not approve a selection or establish scientific validity.')


def _source_refs(value):
    """Collect explicit object references already carried by the permitted input."""
    result = {}
    if isinstance(value, dict):
        if {'kind', 'object_schema', 'sha256'} <= value.keys():
            try:
                ref = ObjectRef.parse(value).as_dict()
            except StateStoreError:
                pass
            else:
                result[digest(ref)] = ref
        for item in value.values():
            result.update(_source_refs(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_source_refs(item))
    return result


def saved_context(view, call_id):
    """Read the call's own source snapshot; never scan unrelated research text."""
    from edara.agent.output_context import scientific_prompt
    from edara.agent.output_composition import raw_content
    from edara.llm.client import parse_json_response
    call = view.get('model_calls', call_id)
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Diagnostic requires an explicitly named complete saved response.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    source = view.at(StateRef.parse(call['prepared_state_ref']))
    prompt = scientific_prompt(view, request)
    # Existing correction suffix is a separate bounded instruction, not JSON input.
    body = json.loads(prompt.split('\n<output_correction>\n', 1)[0])
    if body.get('operation') not in STAGES or not isinstance(body.get('inputs'), dict):
        raise StateStoreError('Saved request is not a supported Proposal response operation.')
    inputs = deepcopy(body['inputs'])
    refs = _source_refs(inputs)
    evidence = inputs.get('evidence_view')
    if isinstance(evidence, dict) and 'source_evidence_view_sha256' in evidence:
        ref = source.reference('research_artifacts', evidence['source_evidence_view_sha256'])
        if ref is None:
            raise StateStoreError('Saved model Evidence projection lost its native source.')
        native = source.read_object(ref)
        from edara.agent.proposal_evidence_v5 import model_input, verify_sources
        verify_sources(native, source.read_object)
        if model_input(native) != evidence:
            raise StateStoreError('Saved Evidence projection differs from its authenticated source.')
        inputs['evidence_view'] = native
        refs[digest(ref.as_dict())] = ref.as_dict()
        refs.update(_source_refs(native))
    # Native input artifacts, including the question/candidates, are useful source
    # anchors for feedback. Only exact payload matches are admitted.
    from edara.agent.proposal_contracts import _digest as artifact_digest
    for value in inputs.values():
        if isinstance(value, dict) and 'schema_version' in value:
            ref = source.reference('research_artifacts', artifact_digest(value))
            if ref is not None and source.read_object(ref) == value:
                refs[digest(ref.as_dict())] = ref.as_dict()
    raw = raw_content(view, call_id)
    value, parsing = parse_json_response(raw)
    contract = body.get('response_contract')
    method_schema = contract.get('method_schema') if isinstance(contract, dict) else None
    return dict(operation=body['operation'], value=value, inputs=inputs,
        rubrics=body.get('proposal_rubrics'), coverage_manifest=body.get('coverage_manifest'),
        method_schema=method_schema, response_task=deepcopy(body.get('response_task')),
        assessment_records=deepcopy(body.get('comparison_assessments')), allowed_refs=list(refs.values()),
        binding=dict(source_state_ref=source.state_ref.as_dict(), observed_state_ref=view.state_ref.as_dict(),
            call_id=call_id, request_ref=deepcopy(call['request_ref']), response_ref=deepcopy(call['response_ref']),
            raw_text_sha256=hashlib.sha256(raw.encode('utf-8')).hexdigest(), parsing_transforms=parsing,
            original_response_contract=deepcopy(contract), diagnostic_contract=VERSION,
            **_capacity_binding(request)))


def _capacity_binding(request):
    if 'capacity_decision' not in request:
        return {}
    from edara.agent.model_capacity import validate_capacity_decision
    return dict(capacity_decision=deepcopy(validate_capacity_decision(request['capacity_decision'])))


def capture_diagnostic(run_root, call_id, *, questions=()):
    from edara.agent.runtime_registration import CODECS, VALIDATORS
    from edara.agent.store_v2 import AgentStateStoreV2
    with AgentStateStoreV2.open(run_root, codecs=CODECS, validators=VALIDATORS,
            writable=False, audit_on_open=False, allow_codec_superset=True) as store:
        context = saved_context(store.view(), call_id)
        return inspect_response(**context, questions=questions)


def development_context(view):
    """Export native recovery attribution, never a caller-supplied assistance flag."""
    from edara.agent.stage_checkpoints import continuation_refs
    from edara.agent.engineering_repair import RESPONSE_REPAIR, CAPACITY_REPAIR
    records = []
    for _, ref in continuation_refs(view):
        row = view.continuation_metadata(ref)
        if row.get('schema_version') != 'edara.checkpoint-continuation/v9':
            continue
        repair = row.get('repair', {})
        window = repair.get('response_window')
        if repair.get('schema_version') not in {RESPONSE_REPAIR, CAPACITY_REPAIR} or not isinstance(window, dict):
            raise StateStoreError('Response-contract continuation lacks its explicit recovery attribution.')
        if (window.get('schema_version') not in {DELIVERY, DELIVERY_V2, DELIVERY_V3}
                or window.get('assisted_development') is not True):
            raise StateStoreError('Response recovery must retain its assisted-development boundary.')
        records.append(dict(continuation_ref=ref.as_dict(), window_id=window['window_id'],
            source_state_ref=deepcopy(window['source_state_ref']), source_call_id=window['source_call_id'],
            diagnostic_questions_sha256=digest(window['diagnostic_questions']),
            diagnostic_question_count=len(window['diagnostic_questions']),
            assisted_development=True, contract_version=VERSION,
            **({'capacity_transition': deepcopy(repair['capacity_transition'])}
               if repair['schema_version'] == CAPACITY_REPAIR else {})))
    request_contracts = []
    if records:
        from edara.agent.output_context import scientific_prompt
        window_ids = {row['window_id'] for row in records}
        start = min(row['source_state_ref']['sequence'] for row in records)
        for call_id, ref in view.references('model_calls'):
            call = view.read_object(ref)
            if call['prepared_state_ref']['sequence'] < start:
                continue
            request = view.read_object(ObjectRef.parse(call['request_ref']))
            prompt = scientific_prompt(view, request)
            try:
                body = json.loads(prompt.split('\n<output_correction>\n', 1)[0])
            except json.JSONDecodeError:
                continue  # Policy and tool traffic need not be a Proposal body.
            delivery = body.get('response_delivery', {}) if isinstance(body, dict) else {}
            if delivery.get('window_id') not in window_ids:
                continue
            contract = body.get('response_contract')
            if (not isinstance(contract, dict) or contract.get('schema_version') != VERSION
                    or contract.get('operation') not in STAGES
                    or delivery.get('schema_version') not in {DELIVERY, DELIVERY_V2, DELIVERY_V3}):
                raise StateStoreError('Response-window request lacks its explicit contract version.')
            row = dict(call_id=call_id, request_ref=deepcopy(call['request_ref']),
                phase=call['phase'], response_contract=deepcopy(contract),
                response_delivery=deepcopy(delivery), **_capacity_binding(request))
            if 'response_task' in body:
                row['response_task'] = deepcopy(validate_response_task(body['response_task']))
            if 'response_attempt' in body:
                row['response_attempt'] = deepcopy(body['response_attempt'])
            if call.get('response_ref') is not None:
                from edara.agent.model_transport import read_provider_delivery
                raw, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),
                    model_id=request['model_identity']['model_id'], usage=call['usage'], view=view)
                row['provider_delivery'] = dict(classify_delivery(raw),
                    response_ref=deepcopy(call['response_ref']))
            elif call['phase'] == 'dispatched':
                row['provider_delivery'] = classify_delivery(None, uncertain=True)
            request_contracts.append(row)
    return dict(schema_version=CONTEXT, attribution='assisted_development' if records else 'no_response_recovery_record',
        autonomous_evaluation_claim=False, response_recoveries=records,
        request_contracts=request_contracts,
        boundary='Development sample. Absence of this recovery record does not establish absence of other intervention.')
