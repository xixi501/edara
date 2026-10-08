"""Readable whole Review contract; delivered materials are not reviewed materials."""
from copy import deepcopy
import json
import re
from .store_v2 import StateStoreError
from .skill_contracts import canonical_sha256 as digest
from .output_feedback import ModelOutputError
from .proposal_review_v3 import build_materials, prior_findings, _finding, _exact, _text

IMPLEMENTATION = 'proposal-review/v6'
SCHEMA = 'edara.proposal-review-dossier/v4'
CORE = {
    'goal': 'Does the entire original objective, scope and every explicit subquestion remain answered?',
    'hypothesis': 'Are hypotheses and competing explanations falsifiable and supported without overclaim?',
    'method': 'Assess methods, baselines, confounders and identifiability.',
    'experiment_analysis': 'Check groups, rounds, repetitions, variables, units, metrics, analysis inputs/outputs, oracle and decision rules.',
    'evidence_counterevidence': 'Assess evidence, counterevidence, limitations and open questions, including evidence against the design.',
    'execution': 'Check actual execution constraints, resources, commitments and preflight blockers.',
    'cross_material': 'Jointly reconcile definitions, dependencies, units, metrics and decision rules across materials; disclose all unresolved conflicts.',
    'historical_objections': 'Address every prior objection explicitly; retention or source-grounded resolution is mandatory.',
}


def pointer(root, path):
    if not isinstance(path, str) or not path.startswith('/'):
        raise ModelOutputError('Review references must be original material JSON pointers.')
    value = root
    try:
        for part in path[1:].split('/'):
            part = part.replace('~1', '/').replace('~0', '~')
            if isinstance(value, list):
                if not part.isdigit() or str(int(part)) != part:
                    raise ValueError()
                value = value[int(part)]
            else:
                value = value[part]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ModelOutputError('Review references a missing original material path: ' + path) from exc
    return value


def _escape(key):
    return str(key).replace('~', '~0').replace('/', '~1')


def questions(inputs):
    roots = dict(goal='research_goal', hypothesis='candidate', method='method',
        experiment_analysis='experiment', evidence_counterevidence='evidence_view',
        execution='execution_preflight', historical_objections='review_history')
    result = [dict(question_id=k, question=v,
        required_source='/' + roots[k] if k in roots and roots[k] in inputs else None)
        for k, v in CORE.items()]
    result[6]['question'] += ' Cite at least two different material roots when available.'
    # Exact textual obligations, not inferred summaries. Every original goal item
    # and every nonempty source-text sentence/list entry remains separately bound.
    texts = []
    def visit(value, path):
        if isinstance(value, dict):
            for k, child in sorted(value.items()):
                if k in {'text', 'source_text', 'topic', 'intent', 'question', 'subquestion', 'completion_condition'} and isinstance(child, str):
                    texts.append((path + '/' + _escape(k), child))
                elif isinstance(child, (dict, list)):
                    visit(child, path + '/' + _escape(k))
        elif isinstance(value, list):
            for i, child in enumerate(value):
                if isinstance(child, str): texts.append((path + '/' + str(i), child))
                else: visit(child, path + '/' + str(i))
    for key in ('research_goal', 'research_goal_sources'):
        visit(inputs.get(key, []), '/' + key)
    for path, text in texts:
        for part in re.split(r'(?<=[。！？])|\n+', text):
            if part.strip():
                result.append(dict(question_id='G' + str(len(result)-len(CORE)+1),
                    question=part, required_source=path))
    for index, evidence in enumerate(inputs['evidence_view'].get('evidence', [])):
        result.append(dict(question_id='E' + str(index + 1),
            question='Assess this complete evidence record, its relevance, limitations and whether it supports or contradicts the design. Do not omit counterevidence.',
            required_source='/evidence_view/evidence/' + str(index)))
    return result


def packet(inputs):
    # Keep ALL original fields, including unknown extensions and all scientific
    # identities. Only the generated hash catalog is moved to the audit dossier.
    sources = build_materials(inputs, whole_fields=True)
    by_id = {s['source_id']: s['path'] for s in sources}
    history = []
    mapping = []
    for i, old in enumerate(prior_findings(sources), 1):
        row = deepcopy(old)
        row['finding_id'] = 'F' + str(i)
        row['source_ids'] = [by_id[k] for k in old['source_ids']]
        history.append(row)
        mapping.append(dict(alias=row['finding_id'], original=old))
    model = dict(materials=deepcopy(inputs), questions=questions(inputs),
        previous_findings=history,
        evidence_ids=[r['evidence_id'] for r in inputs['evidence_view'].get('evidence', [])])
    audit = dict(frozen_inputs_sha256=digest(inputs), sources=sources, finding_mapping=mapping,
        model_packet_sha256=digest(model), material_delivery='complete_originals_provided',
        reviewed_by_model=False)
    assert model['materials'] == inputs
    return model, audit


def _references(refs, inputs):
    if not isinstance(refs, list) or not refs or any(not isinstance(x, str) for x in refs) or len(set(refs)) != len(refs):
        raise ModelOutputError('Scientific assessment requires nonempty distinct original source references.')
    for ref in refs: pointer(inputs, ref)


def _indexes(indexes, issues):
    if not isinstance(indexes, list) or any(type(i) is not int or not 0 <= i < len(issues) for i in indexes) or len(set(indexes)) != len(indexes):
        raise ModelOutputError('Scientific issue indexes differ from the actual issues.')


def validate_final(payload, inputs):
    _exact(payload, ('assessments', 'issues', 'finding_dispositions'), 'Readable Review requires three formal products.')
    model, _ = packet(inputs)
    issues = payload['issues']
    if not isinstance(issues, list): raise ModelOutputError('Scientific issues must be a list.')
    for issue in issues: _finding(issue, model['evidence_ids'])
    if len({digest(i) for i in issues}) != len(issues): raise ModelOutputError('Duplicate scientific issue.')
    rows = payload['assessments']
    required = {q['question_id']: q for q in model['questions']}
    if not isinstance(rows, list) or len(rows) != len(required):
        raise ModelOutputError('Missing mandatory scientific assessment or original goal.')
    seen = set()
    for row in rows:
        _exact(row, ('question_id', 'status', 'conclusion', 'source_refs', 'issue_indexes'), 'Invalid scientific assessment.')
        key = row['question_id']
        if not isinstance(key, str) or key not in required or key in seen:
            raise ModelOutputError('Duplicate or unknown scientific question.')
        seen.add(key); _text(row['conclusion']); _references(row['source_refs'], inputs); _indexes(row['issue_indexes'], issues)
        if row['status'] not in {'no_blocker', 'blocking', 'not_assessed', 'not_applicable'}:
            raise ModelOutputError('Unknown scientific assessment status.')
        if row['status'] == 'not_assessed': raise ModelOutputError('Mandatory science remains unreviewed.')
        if row['status'] == 'not_applicable' and (key.startswith(('G','E')) or key in {'goal', 'historical_objections', 'cross_material'}):
            raise ModelOutputError('Original goals, history and cross-material checks cannot be waived.')
        if row['status'] == 'blocking' and not row['issue_indexes']:
            raise ModelOutputError('Unresolved scientific conflict requires a blocking issue.')
        if row['status'] in {'no_blocker', 'not_applicable'} and row['issue_indexes']:
            raise ModelOutputError('Nonblocking assessment contradicts its blocking issue references.')
        if key == 'cross_material' and len(inputs) > 1 and len({r.split('/')[1] for r in row['source_refs']}) < 2:
            raise ModelOutputError('Cross-material assessment requires references to different materials.')
        source = required[key]['required_source']
        if source is not None and source not in row['source_refs']:
            raise ModelOutputError('Original subquestion lacks its exact original source binding.')
    dispositions = payload['finding_dispositions']
    findings = {r['finding_id']: r for r in model['previous_findings']}
    if not isinstance(dispositions, list) or len(dispositions) != len(findings):
        raise ModelOutputError('Every historical objection requires a disposition.')
    seen = set()
    for row in dispositions:
        _exact(row, ('finding_id','status','issue_indexes','source_ids','reason'), 'Invalid historical disposition.')
        key = row['finding_id']
        if not isinstance(key, str) or key not in findings or key in seen:
            raise ModelOutputError('Historical disposition has an unknown or duplicate identity.')
        seen.add(key); _text(row['reason']); _references(row['source_ids'], inputs); _indexes(row['issue_indexes'], issues)
        original = findings[key]
        if not set(original['source_ids']) <= set(row['source_ids']):
            raise ModelOutputError('Historical objection lost its exact source.')
        if row['status'] == 'retained':
            def identical(issue):
                return issue['message'] == original['finding']['message'] if original['legacy_finding'] else issue == original['finding']
            if not any(identical(issues[i]) for i in row['issue_indexes']):
                raise ModelOutputError('Retained objection must remain an actual final issue.')
        elif row['status'] != 'resolved' or row['issue_indexes']:
            raise ModelOutputError('Resolution requires a source-grounded reason and no retained issue index.')
    return deepcopy(payload)


def messages(inputs):
    from .proposal_model_ports import _REVIEWER_SYSTEM
    from .proposal_contracts import PROPOSAL_REVIEW_RULES
    body, _ = packet(inputs)
    return dict(system=_REVIEWER_SYSTEM, prompt=json.dumps(dict(
        operation='proposal.review.readable', contract=dict(
            assessments='Exactly one {question_id,status:no_blocker|blocking|not_assessed|not_applicable,conclusion,source_refs,issue_indexes} per question. Cite original JSON pointers relative to materials. Explain findings briefly but concretely. Blocking assessments require issue indexes. Never claim review based only on delivery.',
            issues='List of {rule_id,evidence_ids,message}; use only supplied Evidence IDs and allowed rules.',
            allowed_rules=sorted(PROPOSAL_REVIEW_RULES),
            finding_dispositions='Exactly one {finding_id,status:retained|resolved,issue_indexes,source_ids,reason} per previous finding. source_ids are original material JSON pointers. Preserve retained findings as identical issues; a resolved finding needs source-grounded justification.'),
        instruction='Independently review the complete original research design. All scientific materials are readable originals, not summaries. Check all questions, counterevidence, cross-material conflicts and prior objections. Return only the three formal JSON products, with necessary public justification. Do not reproduce private reasoning, hash catalogs or full materials. No scientific acceptance from delivery alone. Do not weaken the original goal or gates.',
        inputs=dict(body, review_composition=dict(implementation=IMPLEMENTATION,
            root_sha256=digest(dict(implementation=IMPLEMENTATION, frozen_inputs=inputs)),
            node_id='whole-design', purpose='readable', role='scientific_reviewer'))), ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def validate_dossier(value):
    from edara.errors import ArtifactValidationError
    try:
        _exact(value, ('schema_version','implementation','frozen_inputs','delivery_audit','attempts','final_response','final_receipt_sha256','authorization_ref'), 'Invalid readable dossier.')
        if value['schema_version'] != SCHEMA or value['implementation'] != IMPLEMENTATION:
            raise ModelOutputError('Readable dossier version differs.')
        if value['delivery_audit'] != packet(value['frozen_inputs'])[1]:
            raise ModelOutputError('Readable dossier changed complete delivered materials.')
        validate_final(value['final_response'], value['frozen_inputs'])
        if len(value['attempts']) != 1:
            raise ModelOutputError('Readable trial must have exactly one response.')
        row = value['attempts'][0]
        _exact(row, ('call_id','status','receipt_sha256','payload_sha256'), 'Invalid actual Review response binding.')
        from .store_v2 import ObjectRef
        authorization = ObjectRef.parse(value['authorization_ref'])
        if authorization.kind != 'review_handoff' or authorization.object_schema != 'edara.review-handoff/v1':
            raise ModelOutputError('Readable dossier has an unrelated authorization.')
        if not isinstance(row['call_id'], str) or not row['call_id'].startswith('call-'):
            raise ModelOutputError('Readable dossier has no actual call identity.')
        if row['status'] != 'completed' or row['receipt_sha256'] != value['final_receipt_sha256'] or row['payload_sha256'] != digest(value['final_response']):
            raise ModelOutputError('Readable dossier final response binding differs.')
    except (ModelOutputError, KeyError, TypeError, ValueError) as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return deepcopy(value)

class ReviewTrialFailed(StateStoreError):
    """A one-shot delivery failure is neither a scientific rejection nor a retry."""
    def __init__(self, category, message):
        self.category = category
        super().__init__(message)


def response_category(response):
    choice = response['choices'][0]
    message = choice['message']
    if choice.get('finish_reason') == 'length': return 'truncated'
    if not (message.get('content') or '').strip():
        return 'final_missing' if (message.get('reasoning_content') or '').strip() else 'empty'
    return 'answer'


def result(inputs, payload, receipt, usage, call_id, authorization_ref):
    from .proposal_review_v3 import BatchedReviewResult
    validate_final(payload, inputs)
    row=dict(call_id=call_id, status='completed', receipt_sha256=digest(receipt),payload_sha256=digest(payload))
    dossier=dict(schema_version=SCHEMA,implementation=IMPLEMENTATION,frozen_inputs=deepcopy(inputs),
        delivery_audit=packet(inputs)[1],attempts=[row],final_response=deepcopy(payload),
        final_receipt_sha256=digest(receipt),authorization_ref=authorization_ref)
    validate_dossier(dossier)
    return BatchedReviewResult(payload['issues'],(receipt,),(usage,),dossier)


def run(port, inputs):
    from .review_handoff import current, COLLECTION
    from .research_memory import ContextBudgetExceeded
    from edara.errors import ArtifactValidationError
    model=port.model; view=model.transport.journal.store.view()
    grant=current(view,model._operation_prefix)
    if not grant or digest(inputs)!=grant['frozen_inputs_sha256']:
        raise StateStoreError('Readable whole Review lost its frozen authorization.')
    try:
        payload,receipt,usage=model.call_readable_review(**messages(inputs),max_tokens=131072)
        return result(inputs,payload,receipt,usage,model.call_ids[-1],view.reference(COLLECTION,grant['invocation_id']).as_dict())
    except ContextBudgetExceeded as exc:
        category='truncated' if exc.management.get('cause')=='output_truncated' else 'input_capacity'
        raise ReviewTrialFailed(category,str(exc)) from exc
    except ModelOutputError as exc:
        from .model_transport import read_provider_delivery
        from .store_v2 import ObjectRef
        category='format_invalid'
        if model.call_ids:
            view=model.transport.journal.store.view(); call=view.get('model_calls',model.call_ids[-1])
            request=view.read_object(ObjectRef.parse(call['request_ref']))
            response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
            kind=response_category(response)
            if kind!='answer': category=kind
        raise ReviewTrialFailed(category,str(exc)) from exc


def audit(view,batch,prepared,execution):
    import hashlib
    from .review_handoff import current, COLLECTION, trial_call, validate_request
    from .proposal_review_v3 import saved_full_inputs
    from .model_transport import read_provider_delivery, research_request_sha256, provider_response_content
    from .output_context import scientific_prompt
    from .store_v2 import ObjectRef
    from .research_contracts import RESEARCH_MODEL_CALL_SCHEMA_V2
    invocation=prepared['invocation']['invocation_id']; grant=current(view,invocation)
    if not grant: raise StateStoreError('Readable dossier has no one-shot authorization.')
    call=trial_call(view,grant)
    if not call or call['phase'] not in {'received','committed'}:
        raise StateStoreError('Readable Review has no durable response.')
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    validate_request(view,prepared,request,json.loads(scientific_prompt(view,request)))
    response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
    if response_category(response)!='answer': raise StateStoreError('No complete final answer can supply a scientific verdict.')
    from edara.llm.client import parse_json_response
    content=provider_response_content(response); payload,_=parse_json_response(content)
    receipts=[view.read_object(r) for r in batch.audit_refs if r.kind=='research_artifact' and r.object_schema==RESEARCH_MODEL_CALL_SCHEMA_V2]
    matches=[r for r in receipts if r['request_sha256']==research_request_sha256(request['model_identity'],request['messages']) and r['response_sha256']==hashlib.sha256(content.encode()).hexdigest()]
    if len(matches)!=1: raise StateStoreError('Readable Review requires its exact provider receipt.')
    receipt=matches[0]
    connections=sum(view.read_object(r)['invocation_id']==call['call_id'] for _,r in view.references('network_operations'))
    usage=dict(cost_microusd=receipt['cost_microusd'] or 0,executor_calls=1,model_calls=1,network_requests=connections or 1)
    rebuilt=result(saved_full_inputs(view,invocation),payload,receipt,usage,call['call_id'],view.reference(COLLECTION,invocation).as_dict())
    dossiers=[view.read_object(r) for r in batch.audit_refs if r.kind=='research_artifact' and r.object_schema==SCHEMA and r.sha256 in execution['output_artifact_sha256']]
    if dossiers!=[rebuilt.dossier] or digest(receipt) not in execution['output_artifact_sha256']:
        raise StateStoreError('Readable scientific verdict differs from original response or complete materials.')
    return rebuilt

# These prospective entry points are deliberately not called by the v6 trial.
# A future authorization must bind the v7 prompt before using its v5 dossier.
STRICT_IMPLEMENTATION = 'proposal-review/v7'
STRICT_SCHEMA = 'edara.proposal-review-dossier/v5'


def _specific_reference(inputs, path):
    """A concrete field or explicit empty container, not a nonempty subtree."""
    value = pointer(inputs, path)
    return not isinstance(value, (dict, list)) or not value


def validate_strict_final(payload, inputs):
    """Validate prospective scientific assessments without changing v4 replay."""
    validate_final(payload, inputs)
    required = {q['question_id']: q for q in questions(inputs)}
    for row in payload['assessments']:
        if row['status'] not in {'no_blocker', 'blocking'}:
            raise ModelOutputError('Every mandatory scientific question requires an actual assessment; not_applicable cannot waive it.')
        concrete = [ref for ref in row['source_refs'] if _specific_reference(inputs, ref)]
        source = required[row['question_id']]['required_source']
        if source is not None:
            concrete = [ref for ref in concrete if ref == source or ref.startswith(source + '/')]
        if not concrete:
            raise ModelOutputError('Scientific assessment requires a specific original field within its required material, not only a material root.')
        if row['question_id'] == 'cross_material' and len(inputs) > 1:
            if len({ref.split('/')[1] for ref in concrete}) < 2:
                raise ModelOutputError('Cross-material assessment requires specific original fields from at least two different materials.')
    return deepcopy(payload)


def strict_messages(inputs):
    """Build the opt-in v7 prompt; legacy grants continue to bind messages()."""
    current = messages(inputs)
    body = json.loads(current['prompt'])
    body['operation'] = 'proposal.review.readable.strict'
    body['contract']['assessments'] = (
        'Exactly one {question_id,status:no_blocker|blocking,conclusion,source_refs,issue_indexes} '
        'per mandatory core, G and E question. None may be waived as not_applicable or not_assessed. '
        'Cite original JSON pointers relative to materials, including each exact required_source. '
        'For each nonempty required material or evidence record, also cite at least one concrete '
        'field within it; a nonempty object or list alone is insufficient. An empty original '
        'container is a valid reference for the fact that it is empty, not proof that the design '
        'passes. Cross-material assessments must cite concrete fields from at least two different '
        'material roots. Explain findings briefly but concretely. Blocking assessments require '
        'issue indexes. If a required scientific element is missing, assess that absence and '
        'record any resulting blocker. Never claim scientific review based only on delivery or '
        'on a reference being structurally valid.')
    body['inputs']['review_composition'].update(
        implementation=STRICT_IMPLEMENTATION,
        root_sha256=digest(dict(implementation=STRICT_IMPLEMENTATION, frozen_inputs=inputs)))
    current['prompt'] = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return current


def validate_strict_dossier(value):
    """Validate a v5 dossier explicitly; do not reinterpret a stored v4 dossier."""
    from edara.errors import ArtifactValidationError
    if not isinstance(value, dict) or value.get('schema_version') != STRICT_SCHEMA or value.get('implementation') != STRICT_IMPLEMENTATION:
        raise ArtifactValidationError('Strict readable dossier version differs.')
    # The audit and receipt shape is unchanged. Reuse those mechanical checks on
    # a copy, then validate the stronger science contract against the originals.
    common = deepcopy(value)
    common.update(schema_version=SCHEMA, implementation=IMPLEMENTATION)
    validate_dossier(common)
    try:
        validate_strict_final(value['final_response'], value['frozen_inputs'])
    except ModelOutputError as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return deepcopy(value)


def strict_result(inputs, payload, receipt, usage, call_id, authorization_ref):
    """Build a v5 result only through an explicit future v7-authorized caller."""
    from .proposal_review_v3 import BatchedReviewResult
    validate_strict_final(payload, inputs)
    common = result(inputs, payload, receipt, usage, call_id, authorization_ref)
    dossier = deepcopy(common.dossier)
    dossier.update(schema_version=STRICT_SCHEMA, implementation=STRICT_IMPLEMENTATION)
    validate_strict_dossier(dossier)
    return BatchedReviewResult(common.issues, common.receipts, common.usages, dossier)
