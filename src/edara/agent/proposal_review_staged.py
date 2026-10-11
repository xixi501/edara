"""Prospective serial scientific assessments and independent whole-design synthesis."""
from copy import deepcopy
import json
from . import proposal_review_readable as readable
from .proposal_review_v3 import _exact, _text, _finding
from .skill_contracts import canonical_sha256 as digest
from .output_feedback import ModelOutputError

IMPLEMENTATION = 'proposal-review/v8'
SCHEMA = 'edara.proposal-review-dossier/v6'
CITED_SCHEMA = 'edara.proposal-review-dossier/v7'
CITED_IMPLEMENTATION = 'proposal-review/v9'
REASONING_SCHEMA = 'edara.proposal-review-dossier/v8'
REASONING_IMPLEMENTATION = 'proposal-review/v10'
FORMAL_SCHEMA = 'edara.proposal-review-dossier/v9'
FORMAL_IMPLEMENTATION = 'proposal-review/v11'
MISSING_SCHEMA = 'edara.proposal-review-dossier/v10'
MISSING_IMPLEMENTATION = 'proposal-review/v12'
OPERATION = 'proposal.review.staged'
UNIT_OUTPUT = 16384
FINAL_OUTPUT = 32768
UNIT_TIMEOUT = 900
FINAL_TIMEOUT = 1800


def assessment(row, inputs, question, issues):
    _exact(row, ('question_id', 'status', 'conclusion', 'source_refs', 'issue_indexes'), 'Invalid scientific assessment.')
    if row['question_id'] != question['question_id'] or row['status'] not in {'no_blocker', 'blocking'}:
        raise ModelOutputError('Mandatory question must be independently assessed, not waived.')
    _text(row['conclusion']); readable._references(row['source_refs'], inputs)
    readable._indexes(row['issue_indexes'], issues)
    if (row['status'] == 'blocking') != bool(row['issue_indexes']):
        raise ModelOutputError('Scientific assessment and blocking issues disagree.')
    concrete = [p for p in row['source_refs'] if readable._specific_reference(inputs, p)]
    source = question['required_source']
    if source is not None:
        if source not in row['source_refs']:
            raise ModelOutputError('Question lost its exact required original source.')
        concrete = [p for p in concrete if p == source or p.startswith(source + '/')]
    if not concrete:
        raise ModelOutputError('Assessment needs a concrete original field, not a material root.')
    if row['question_id'] == 'cross_material' and len(inputs) > 1 and len({p.split('/')[1] for p in concrete}) < 2:
        raise ModelOutputError('Cross-material assessment requires concrete fields in different materials.')


def dispositions(rows, inputs, issues, required):
    if not isinstance(rows, list) or len(rows) != len(required):
        raise ModelOutputError('Every historical objection requires an explicit disposition.')
    seen = set()
    for row in rows:
        _exact(row, ('finding_id','status','issue_indexes','source_ids','reason'), 'Invalid historical disposition.')
        key = row['finding_id']
        if not isinstance(key, str) or key not in required or key in seen:
            raise ModelOutputError('Unknown or duplicate historical objection.')
        seen.add(key); _text(row['reason'])
        readable._references(row['source_ids'], inputs); readable._indexes(row['issue_indexes'], issues)
        old = required[key]
        if not set(old['source_ids']) <= set(row['source_ids']):
            raise ModelOutputError('Historical objection lost its original sources.')
        if row['status'] == 'retained':
            same = lambda issue: issue['message'] == old['finding']['message'] if old['legacy_finding'] else issue == old['finding']
            if not any(same(issues[i]) for i in row['issue_indexes']):
                raise ModelOutputError('Retained objection is missing from actual issues.')
        elif row['status'] != 'resolved' or row['issue_indexes']:
            raise ModelOutputError('Resolved objection requires justification without retained issue indexes.')


def validate_unit(payload, inputs, question_id):
    _exact(payload, ('assessment','issues','finding_dispositions'), 'A question review needs three formal products.')
    packet, _ = readable.packet(inputs)
    questions = {q['question_id']: q for q in packet['questions']}
    if question_id not in questions or not isinstance(payload['issues'], list):
        raise ModelOutputError('Unknown question or malformed issues.')
    for issue in payload['issues']:
        _finding(issue, packet['evidence_ids'])
    if len({digest(i) for i in payload['issues']}) != len(payload['issues']):
        raise ModelOutputError('Duplicate question issue.')
    assessment(payload['assessment'], inputs, questions[question_id], payload['issues'])
    required = {f['finding_id']: f for f in packet['previous_findings']} if question_id == 'historical_objections' else {}
    dispositions(payload['finding_dispositions'], inputs, payload['issues'], required)
    return deepcopy(payload)


def stage_findings(units):
    return [dict(finding_id=q + ':' + str(i), question_id=q, issue=deepcopy(issue),
                 source_refs=deepcopy(unit['assessment']['source_refs']))
            for q, unit in units.items() for i, issue in enumerate(unit['issues'])]


def validate_final(payload, inputs, units):
    _exact(payload, ('assessments','issues','finding_dispositions','stage_dispositions'), 'Independent synthesis must adjudicate all question reviews.')
    expected = [q['question_id'] for q in readable.questions(inputs)]
    if list(units) != expected:
        raise ModelOutputError('Whole Review lacks complete ordered question reviews.')
    for q, unit in units.items(): validate_unit(unit, inputs, q)
    common = {k: payload[k] for k in ('assessments','issues','finding_dispositions')}
    readable.validate_strict_final(common, inputs)
    required = {r['finding_id']: r for r in stage_findings(units)}
    rows = payload['stage_dispositions']
    if not isinstance(rows, list) or len(rows) != len(required):
        raise ModelOutputError('Every question-level blocker needs a whole-review disposition.')
    seen = set()
    for row in rows:
        _exact(row, ('finding_id','status','issue_indexes','source_refs','reason'), 'Invalid whole-review blocker disposition.')
        key = row['finding_id']
        if not isinstance(key,str) or key not in required or key in seen:
            raise ModelOutputError('Unknown or duplicate question-level blocker.')
        seen.add(key); _text(row['reason']); readable._references(row['source_refs'], inputs)
        readable._indexes(row['issue_indexes'], payload['issues'])
        if not any(readable._specific_reference(inputs, p) for p in row['source_refs']):
            raise ModelOutputError('Blocker resolution needs concrete scientific grounds.')
        if row['status'] == 'retained':
            if not any(payload['issues'][i] == required[key]['issue'] for i in row['issue_indexes']):
                raise ModelOutputError('A retained stage blocker cannot disappear from final issues.')
        elif row['status'] != 'resolved' or row['issue_indexes']:
            raise ModelOutputError('A stage blocker requires retention or explicit sourced resolution.')
    return deepcopy(payload)


def messages(inputs, phase, units=None, feedback=None):
    """Full originals on every request; only formal products travel between stages."""
    body = json.loads(readable.strict_messages(inputs)['prompt'])
    body['operation'] = OPERATION
    packet = body['inputs']
    packet['review_composition'] = dict(implementation=IMPLEMENTATION,
        root_sha256=digest(dict(implementation=IMPLEMENTATION, frozen_inputs=inputs)),
        node_id=phase, purpose='synthesis' if phase == 'final' else 'question', role='scientific_reviewer')
    if phase != 'final':
        matches = [q for q in packet['questions'] if q['question_id'] == phase]
        if len(matches) != 1: raise ModelOutputError('Unknown review phase.')
        packet['questions'] = matches
        if phase != 'historical_objections': packet['previous_findings'] = []
        body['contract'].pop('assessments')
        body['contract']['assessment'] = 'One {question_id,status:no_blocker|blocking,conclusion,source_refs,issue_indexes} for the supplied question only. Include its exact required_source and a concrete field inside it. Cross-material assessment needs concrete fields from two different roots.'
        body['instruction'] = 'Independently assess ONLY the supplied question against ALL complete original materials. Return exactly assessment, issues, finding_dispositions. Public justification and exact citations are required. No private reasoning or material reproduction. Return an empty finding_dispositions list except when historical objections are assigned. Delivery is not review; disclose actual scientific blockers.'
    else:
        if units is None or list(units) != [q['question_id'] for q in readable.questions(inputs)]:
            raise ModelOutputError('Synthesis cannot start before every question is reviewed.')
        for q, value in units.items(): validate_unit(value, inputs, q)
        packet['question_reviews'] = deepcopy(units)
        packet['question_findings'] = stage_findings(units)
        body['contract']['stage_dispositions'] = 'One {finding_id,status:retained|resolved,issue_indexes,source_refs,reason} per question_findings entry. A retained blocker must be identical in final issues; resolution needs specific original scientific fields and justification.'
        body['instruction'] += ' You are the sole independent whole-design Reviewer. Make your own overall assessment, not a vote or mechanical combination of local passes. Reconcile every question-level blocker, cross-material conflict and historical objection. Return exactly assessments, issues, finding_dispositions, stage_dispositions.'
    if feedback is not None:
        body['delivery_correction'] = deepcopy(feedback)
        body['instruction'] += ' Correct the recorded delivery or format defect; do not change scientific standards or invent a successful review.'
    return dict(system=readable.strict_messages(inputs)['system'],
        prompt=json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(',',':')))


def operation(invocation, phase, variant):
    return invocation + ':model:scientific_reviewer:cycle:' + phase + ':' + variant


def delivery(view, call):
    from .model_transport import read_provider_delivery, provider_response_content
    from .store_v2 import ObjectRef, StateStoreError
    from edara.llm.client import parse_json_response
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    if call['phase'] not in {'received','committed'} or not call['response_ref']:
        raise StateStoreError('Review phase has no saved complete delivery.')
    response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
    category=readable.response_category(response)
    if category!='answer': return category,None,'Provider delivery category: '+category
    try:
        payload,_=parse_json_response(provider_response_content(response))
        if not isinstance(payload,dict): raise ValueError('Expected a JSON object.')
        return 'answer',payload,None
    except (ValueError,TypeError) as exc:
        return 'format_invalid',None,str(exc)[:1000]


def classify(view, call, inputs, phase, units):
    category,payload,error=delivery(view,call)
    if category=='answer':
        try:
            from .review_cycle import for_call
            spec=for_call(view,call)
            if spec and spec['round']['schema_version'] == 'edara.review-cycle-round/v6':
                from . import proposal_rubrics_review as contract
            elif spec and spec['round'].get('dialogue_context') is not None:
                from . import proposal_final_adjudication as contract
            elif spec and spec['round'].get('semantics'):
                from . import review_semantics as contract
            else:
                import sys
                contract=sys.modules[__name__]
            (contract.validate_final(payload,inputs,units) if phase=='final' else contract.validate_unit(payload,inputs,phase))
        except ModelOutputError as exc:
            return 'format_invalid',payload,str(exc)[:1000]
    return category,payload,error


def saved_call(view, invocation, phase, variant):
    from .call_journal import _call_id
    from .model_recovery import latest_call
    key=_call_id(view.state_ref.run_id,operation(invocation,phase,variant))
    return None if view.get('model_calls',key) is None else latest_call(view,key)


def next_variant(view, invocation, phase, variant, category):
    from .review_cycle import ROUNDS
    row=view.get(ROUNDS,invocation)
    if row and row.get('semantics'):
        return row['semantics']['recovery'].get(category) if variant=='default' else None
    from .review_formal_recovery import after as formal_after
    following=formal_after(view,invocation,phase,variant,category)
    if following is not None:return following
    from .review_reasoning_recovery import after
    following = after(view,invocation,phase,variant)
    if following is not None: return following
    from .review_citation_recovery import current, VARIANT
    if variant=='repair' and current(view,invocation,phase) and category=='truncated': return VARIANT
    if variant=='default':
        return 'low' if category=='final_missing' else 'repair' if category in {'format_invalid','truncated'} else None
    return None


def recovered_unit(view, invocation, inputs, phase, units):
    from .store_v2 import StateStoreError
    variant='default'
    for _ in range(4):
        call=saved_call(view,invocation,phase,variant)
        if call is None: raise StateStoreError('Required earlier scientific phase remains invalid.')
        category,payload,error=classify(view,call,inputs,phase,units)
        if category=='answer':return payload
        variant=next_variant(view,invocation,phase,variant,category)
        if variant is None:break
    raise StateStoreError('Required earlier scientific phase remains invalid.')


def expected_messages(view, invocation, phase, variant):
    from .proposal_review_v3 import saved_full_inputs
    from .store_v2 import StateStoreError
    inputs=saved_full_inputs(view,invocation)
    ids=[q['question_id'] for q in readable.questions(inputs)]
    if phase not in ids+['final']: raise StateStoreError('Unknown scientific phase.')
    preceding=ids if phase=='final' else ids[:ids.index(phase)]
    units={q:recovered_unit(view,invocation,inputs,q,{}) for q in preceding}
    feedback=None
    from .review_citation_recovery import VARIANT, feedback as cited_feedback
    from .review_reasoning_recovery import VARIANT as REASONING_VARIANT, feedback as reasoning_feedback
    from .review_formal_recovery import VARIANT as FORMAL_VARIANT, feedback as formal_feedback
    if variant==FORMAL_VARIANT:
        feedback=formal_feedback(view,invocation,phase)
    elif variant==REASONING_VARIANT:
        feedback=reasoning_feedback(view,invocation,phase)
    elif variant==VARIANT:
        feedback=cited_feedback(view,invocation,phase)
    elif variant!='default':
        first=saved_call(view,invocation,phase,'default')
        if first is None: raise StateStoreError('Recovery lacks its actual preceding delivery.')
        category,payload,error=classify(view,first,inputs,phase,units)
        wanted='low' if category=='final_missing' else 'repair' if category in {'format_invalid','truncated'} else None
        if variant!=wanted: raise StateStoreError('Recovery strategy does not match the actual delivery failure.')
        if variant=='repair': feedback=dict(category=category,error=error)
    from .review_cycle import ROUNDS,EXPLICIT_ROUND_SCHEMA,SEMANTIC_ROUND_SCHEMA,DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA,validate_round
    row=view.get(ROUNDS,invocation)
    if row is None: raise StateStoreError('Staged messages require their frozen round.')
    if row['schema_version'] in {DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA}:
        validate_round(row)
        if row['schema_version']==RUBRICS_ROUND_SCHEMA:
            from .proposal_rubrics_review import messages as dialogue_messages
        else:
            from .proposal_final_adjudication import messages as dialogue_messages
        return dialogue_messages(inputs,phase,units if phase=='final' else None,feedback,
            dialogue_context=row['dialogue_context'])
    if row['schema_version']==SEMANTIC_ROUND_SCHEMA:
        validate_round(row)
        from .review_semantics import messages as semantic_messages
        return semantic_messages(inputs,phase,units if phase=='final' else None,feedback)
    if row['schema_version']==EXPLICIT_ROUND_SCHEMA:
        validate_round(row)
        from .review_output_contract import messages as explicit_messages
        return explicit_messages(inputs,phase,units if phase=='final' else None,feedback)
    return messages(inputs,phase,units if phase=='final' else None,feedback)


def validate_request(view,prepared,request,prompt):
    from .review_cycle import for_operation
    from .model_budget_state import read_model_authorization
    from .research_revision import revision_system
    from .evidence_need_context import bound_context, CONTEXT_MARKER
    from .contracts import canonical_json_bytes
    from .context_encoding import LITERAL_WIRE
    from .store_v2 import ObjectRef,StateStoreError
    invocation=prepared['invocation']['invocation_id']
    spec=for_operation(view,request['operation_id'])
    if not spec or spec['round']['invocation_id']!=invocation:
        raise StateStoreError('Staged scientific request lacks its exact round.')
    expected=expected_messages(view,invocation,spec['phase'],spec['variant'])
    system=revision_system(view,invocation,expected['system'],role='scientific_reviewer')
    context=bound_context(view,prepared)
    if context is not None: system+=CONTEXT_MARKER+canonical_json_bytes(context).decode()
    if (prompt!=json.loads(expected['prompt']) or request['messages'][0]['content']!=system
            or request['parameters']!=spec['parameters']
            or request['model_identity']!=read_model_authorization(view)['roles']['scientific_reviewer']['identity']):
        raise StateStoreError('Staged request changed its scientific sources, prior products, reviewer or frozen parameters.')
    capsule=view.read_object(ObjectRef.parse(request['context_ref']))
    if capsule.get('wire_encoding')!=LITERAL_WIRE or capsule['role']!='scientific_reviewer':
        raise StateStoreError('Staged Review requires literal complete readable scientific materials.')
    params=request['parameters']
    wire=dict(model=request['model_identity']['model_id'],messages=request['messages'],max_tokens=params['max_tokens'],temperature=params['temperature'],**params['request_options'])
    if params['response_format_json']: wire['response_format']={'type':'json_object'}
    from edara.llm.request_wire import encode_request_payload
    if len(encode_request_payload(wire,spec['request_wire_encoding']))+1024>spec['input_bound']:
        raise StateStoreError('Actual staged payload exceeds its prepaid complete input envelope.')


def make_result(inputs,units,final,attempts,receipts,usages,round_ref,recovery_refs=None,reasoning_ref=None,formal_ref=None,dialogue_context=None):
    from .proposal_review_v3 import BatchedReviewResult
    rubric=round_ref['object_schema']=='edara.review-cycle-round/v6'
    dialogue=rubric or round_ref['object_schema']=='edara.review-cycle-round/v5'
    semantic=dialogue or round_ref['object_schema']=='edara.review-cycle-round/v4'
    if dialogue:
        if rubric:
            from .proposal_rubrics_review import validate_final as validate_dialogue_final, validate_context
        else:
            from .proposal_final_adjudication import validate_final as validate_dialogue_final, validate_context
        validate_context(dialogue_context);validate_dialogue_final(final,inputs,units)
    elif semantic:
        from .review_semantics import validate_final as validate_semantic_final
        validate_semantic_final(final,inputs,units)
    else:
        validate_final(final,inputs,units)
    dossier=dict(schema_version=SCHEMA,implementation=IMPLEMENTATION,frozen_inputs=deepcopy(inputs),
        delivery_audit=readable.packet(inputs)[1],question_reviews=deepcopy(units),final_response=deepcopy(final),
        attempts=deepcopy(attempts),final_receipt_sha256=digest(receipts[-1]),round_ref=round_ref)
    if recovery_refs:
        dossier.update(schema_version=CITED_SCHEMA,implementation=CITED_IMPLEMENTATION,citation_recovery_refs=recovery_refs)
    if reasoning_ref:
        dossier.update(schema_version=REASONING_SCHEMA,implementation=REASONING_IMPLEMENTATION,
            citation_recovery_refs=recovery_refs or {},reasoning_recovery_ref=reasoning_ref)
    if reasoning_ref and reasoning_ref['object_schema']=='edara.review-reasoning-recovery/v2':
        dossier.update(schema_version=MISSING_SCHEMA,implementation=MISSING_IMPLEMENTATION)
    if formal_ref:
        dossier.update(schema_version=FORMAL_SCHEMA,implementation=FORMAL_IMPLEMENTATION,formal_recovery_ref=formal_ref)
    if semantic:
        from .review_semantics import SCHEMA as semantic_schema, IMPLEMENTATION as semantic_implementation
        if recovery_refs or reasoning_ref or formal_ref:
            raise ModelOutputError('New round cannot adopt historical special recovery grants.')
        dossier.update(schema_version=semantic_schema,implementation=semantic_implementation)
    if dialogue:
        if rubric:
            from .proposal_rubrics_review import SCHEMA as dialogue_schema, IMPLEMENTATION as dialogue_implementation
        else:
            from .proposal_final_adjudication import SCHEMA as dialogue_schema, IMPLEMENTATION as dialogue_implementation
        dossier.update(schema_version=dialogue_schema,implementation=dialogue_implementation,
            dialogue_context=deepcopy(dialogue_context))
    validate_dossier(dossier)
    return BatchedReviewResult(final['issues'],tuple(receipts),tuple(usages),dossier)


def validate_dossier(value):
    from edara.errors import ArtifactValidationError
    from .store_v2 import ObjectRef
    try:
        from .review_semantics import SCHEMA as semantic_schema, IMPLEMENTATION as semantic_implementation
        rubric=value.get('schema_version')=='edara.proposal-review-dossier/v13'
        if rubric:
            from .proposal_rubrics_review import SCHEMA as dialogue_schema, IMPLEMENTATION as dialogue_implementation
        else:
            from .proposal_final_adjudication import SCHEMA as dialogue_schema, IMPLEMENTATION as dialogue_implementation
        dialogue=value.get('schema_version')==dialogue_schema
        semantic=dialogue or value.get('schema_version')==semantic_schema
        missing=value.get('schema_version')==MISSING_SCHEMA
        formal=value.get('schema_version')==FORMAL_SCHEMA
        reasoning=value.get('schema_version')==REASONING_SCHEMA or formal or missing
        recovered=value.get('schema_version')==CITED_SCHEMA or reasoning
        fields=('schema_version','implementation','frozen_inputs','delivery_audit','question_reviews','final_response','attempts','final_receipt_sha256','round_ref')
        extra=('citation_recovery_refs','reasoning_recovery_ref') if reasoning else ('citation_recovery_refs',) if recovered else ()
        if formal:extra+=('formal_recovery_ref',)
        if dialogue:extra+=('dialogue_context',)
        _exact(value,fields+extra,'Invalid staged dossier.')
        if formal:
            ref=ObjectRef.parse(value['formal_recovery_ref'])
            if ref.kind!='review_formal_recovery' or ref.object_schema!='edara.review-formal-recovery/v1':
                raise ModelOutputError('Invalid formal recovery reference.')
        if value['schema_version']!=(dialogue_schema if dialogue else semantic_schema if semantic else MISSING_SCHEMA if missing else FORMAL_SCHEMA if formal else REASONING_SCHEMA if reasoning else CITED_SCHEMA if recovered else SCHEMA) or value['implementation']!=(dialogue_implementation if dialogue else semantic_implementation if semantic else MISSING_IMPLEMENTATION if missing else FORMAL_IMPLEMENTATION if formal else REASONING_IMPLEMENTATION if reasoning else CITED_IMPLEMENTATION if recovered else IMPLEMENTATION):
            raise ModelOutputError('Staged dossier version differs.')
        recovery_refs=value.get('citation_recovery_refs',{})
        if recovered and not reasoning and not recovery_refs: raise ModelOutputError('Recovered dossier lacks its explicit grants.')
        if reasoning:
            ref=ObjectRef.parse(value['reasoning_recovery_ref'])
            if ref.kind!='review_reasoning_recovery' or ref.object_schema!=('edara.review-reasoning-recovery/v2' if missing else 'edara.review-reasoning-recovery/v1'):
                raise ModelOutputError('Invalid reasoning recovery reference.')
        for ref in recovery_refs.values():
            ref=ObjectRef.parse(ref)
            if ref.kind!='review_citation_recovery' or ref.object_schema!='edara.review-citation-recovery/v1':
                raise ModelOutputError('Invalid citation recovery reference.')
        if value['delivery_audit']!=readable.packet(value['frozen_inputs'])[1]:
            raise ModelOutputError('Staged dossier changed delivered full materials.')
        # Canonical JSON sorts dictionary keys: scientific ordering comes from the frozen question list.
        units={q['question_id']:value['question_reviews'][q['question_id']] for q in readable.questions(value['frozen_inputs'])}
        if set(recovery_refs)-set(units): raise ModelOutputError('Unknown recovered scientific phase.')
        if set(units)!=set(value['question_reviews']): raise ModelOutputError('Dossier includes unknown question reviews.')
        if dialogue:
            if rubric:
                from .proposal_rubrics_review import validate_final as validate_dialogue_final, validate_context
            else:
                from .proposal_final_adjudication import validate_final as validate_dialogue_final, validate_context
            validate_context(value['dialogue_context'])
            validate_dialogue_final(value['final_response'],value['frozen_inputs'],units)
        elif semantic:
            from .review_semantics import validate_final as validate_semantic_final
            validate_semantic_final(value['final_response'],value['frozen_inputs'],units)
        else:
            validate_final(value['final_response'],value['frozen_inputs'],units)
        ref=ObjectRef.parse(value['round_ref'])
        if ref.kind!='review_cycle_round' or ref.object_schema not in ({'edara.review-cycle-round/v6'} if rubric else {'edara.review-cycle-round/v5'} if dialogue else {'edara.review-cycle-round/v4'} if semantic else {'edara.review-cycle-round/v1','edara.review-cycle-round/v2','edara.review-cycle-round/v3'}):
            raise ModelOutputError('Dossier lacks its funded frozen round.')
        expected=[]
        for phase in [*units,'final']:
            rows=[r for r in value['attempts'] if r['phase']==phase]
            cited=phase in recovery_refs
            corrected=bool(rows) and rows[-1]['variant']=='formal_repair'
            if corrected and not formal:raise ModelOutputError('Formal strategy lacks its policy.')
            if corrected and (len(rows)<3 or (rows[-2]['variant'],rows[-2]['status'])!=('reasoning_low','format_invalid')):
                raise ModelOutputError('Formal recovery lost its failed low answer.')
            reasoned=corrected or bool(rows) and rows[-1]['variant']=='reasoning_low'
            if reasoned and (not reasoning or cited): raise ModelOutputError('Reasoning strategy lacks its unique policy.')
            if not 1<=len(rows)<=(4 if corrected else 3 if cited or reasoned else 2) or rows[0]['variant']!='default' or rows[-1]['status']!='answer':
                raise ModelOutputError('Dossier omitted a delivered phase or its failure history.')
            for row in rows:
                _exact(row,('phase','variant','call_id','receipt_sha256','payload_sha256','status'),'Invalid phase receipt.')
            if cited and (len(rows)!=3 or [(r['variant'],r['status']) for r in rows[:2]]!=[('default','format_invalid'),('repair','truncated')] or rows[2]['variant']!='cited_low'):
                raise ModelOutputError('Cited recovery lost its exact failures or one-send boundary.')
            allowed_history = ([[('default',category),('repair','final_missing')] for category in ('truncated','format_invalid')] if missing else
                [[('default','truncated')],[('default','truncated'),('repair','truncated')]])
            if reasoned and ([(r['variant'],r['status']) for r in (rows[:-2] if corrected else rows[:-1])] not in allowed_history):
                raise ModelOutputError('Reasoning recovery lost its truncation history.')
            if len(rows)==2 and not reasoned and (rows[0]['status'] not in {'final_missing','format_invalid','truncated'} or rows[1]['variant']!=('low' if rows[0]['status']=='final_missing' else 'repair')):
                raise ModelOutputError('Dossier changed its bounded failure-specific recovery.')
            payload=value['final_response'] if phase=='final' else units[phase]
            if rows[-1]['payload_sha256']!=digest(payload): raise ModelOutputError('Phase result differs from its saved payload binding.')
            expected+=rows
        if expected!=value['attempts'] or len({r['call_id'] for r in expected})!=len(expected) or expected[-1]['receipt_sha256']!=value['final_receipt_sha256']:
            raise ModelOutputError('Dossier receipt order or unique final response differs.')
    except (KeyError,ValueError,TypeError,ModelOutputError) as exc:
        raise ArtifactValidationError(str(exc)) from exc
    return deepcopy(value)


def run(port,inputs):
    from .review_cycle import freeze_round,ROUNDS
    from .research_memory import ContextBudgetExceeded
    from .proposal_review_readable import ReviewTrialFailed
    from .store_v2 import StateStoreError
    model=port.model;store=model.transport.journal.store
    freeze_round(model,inputs)
    units={}; attempts=[];receipts=[];usages=[]
    from .review_citation_recovery import references, VARIANT
    recovery_refs=references(store.view(),model._operation_prefix)
    from .review_reasoning_recovery import COLLECTION
    reasoning=store.view().reference(COLLECTION,model._operation_prefix)
    reasoning_ref=None if reasoning is None else reasoning.as_dict()
    from .review_formal_recovery import COLLECTION as FORMAL_COLLECTION
    formal=store.view().reference(FORMAL_COLLECTION,model._operation_prefix)
    formal_ref=None if formal is None else formal.as_dict()
    phases=[q['question_id'] for q in readable.questions(inputs)]+['final']
    for phase in phases:
        variant='default'
        for attempt in range(4):
            from .cooperative_pause import check_pause
            check_pause()
            msg=expected_messages(store.view(),model._operation_prefix,phase,variant)
            try:
                model.call_staged_review(phase=phase,variant=variant,**msg)
            except (ModelOutputError,ContextBudgetExceeded):
                pass  # Classify the exact saved delivery, never the exception text alone.
            view=store.view();call=saved_call(view,model._operation_prefix,phase,variant)
            if call is None or not model.last_receipt: raise StateStoreError('Staged phase lacks a durable accounted response.')
            category,payload,error=classify(view,call,inputs,phase,units)
            receipts.append(deepcopy(model.last_receipt));usages.append(deepcopy(model.last_usage))
            attempts.append(dict(phase=phase,variant=variant,call_id=call['call_id'],receipt_sha256=digest(model.last_receipt),payload_sha256=None if payload is None else digest(payload),status=category))
            if category=='answer': break
            following=next_variant(view,model._operation_prefix,phase,variant,category)
            if following is None or attempt==3:
                raise ReviewTrialFailed(category,'Bounded staged delivery exhausted: '+str(error))
            variant=following
        if phase!='final': units[phase]=payload
    return make_result(inputs,units,payload,attempts,receipts,usages,store.view().reference(ROUNDS,model._operation_prefix).as_dict(),recovery_refs,reasoning_ref,formal_ref,
        store.view().get(ROUNDS,model._operation_prefix).get('dialogue_context'))


def audit(view,batch,prepared,result):
    import hashlib
    from .proposal_review_v3 import saved_full_inputs
    from .model_transport import research_request_sha256,provider_response_content,read_provider_delivery
    from .research_contracts import RESEARCH_MODEL_CALL_SCHEMA_V2
    from .store_v2 import ObjectRef,StateStoreError
    from .output_context import scientific_prompt
    from .review_cycle import ROUNDS
    invocation=prepared['invocation']['invocation_id'];inputs=saved_full_inputs(view,invocation)
    saved_receipts=[view.read_object(r) for r in batch.audit_refs if r.kind=='research_artifact' and r.object_schema==RESEARCH_MODEL_CALL_SCHEMA_V2]
    from .review_citation_recovery import references, VARIANT
    recovery_refs=references(view,invocation)
    from .review_reasoning_recovery import COLLECTION
    reasoning=view.reference(COLLECTION,invocation)
    reasoning_ref=None if reasoning is None else reasoning.as_dict()
    from .review_formal_recovery import COLLECTION as FORMAL_COLLECTION
    formal=view.reference(FORMAL_COLLECTION,invocation)
    formal_ref=None if formal is None else formal.as_dict()
    units={};attempts=[];receipts=[];usages=[]
    for phase in [q['question_id'] for q in readable.questions(inputs)]+['final']:
        variant='default'
        for index in range(4):
            call=saved_call(view,invocation,phase,variant)
            if call is None: raise StateStoreError('Scientific dossier omitted an actual phase request.')
            request=view.read_object(ObjectRef.parse(call['request_ref']))
            validate_request(view,prepared,request,json.loads(scientific_prompt(view,request)))
            category,payload,error=classify(view,call,inputs,phase,units)
            raw,_=read_provider_delivery(view.read_blob(ObjectRef.parse(call['response_ref'])),model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
            content=provider_response_content(raw,allow_incomplete=True)
            matches=[r for r in saved_receipts if r['request_sha256']==research_request_sha256(request['model_identity'],request['messages']) and r['response_sha256']==hashlib.sha256(content.encode()).hexdigest()]
            if len(matches)!=1: raise StateStoreError('Staged phase requires its unique original provider receipt.')
            receipt=matches[0];receipts.append(receipt)
            connections=sum(view.read_object(r)['invocation_id']==call['call_id'] for _,r in view.references('network_operations'))
            usages.append(dict(cost_microusd=receipt['cost_microusd'] or 0,executor_calls=1,model_calls=1,network_requests=connections or 1))
            attempts.append(dict(phase=phase,variant=variant,call_id=call['call_id'],receipt_sha256=digest(receipt),payload_sha256=None if payload is None else digest(payload),status=category))
            if category=='answer': break
            following=next_variant(view,invocation,phase,variant,category)
            if following is None or index==3: raise StateStoreError('Failed delivery cannot produce a scientific verdict.')
            variant=following
        if phase!='final': units[phase]=payload
    rebuilt=make_result(inputs,units,payload,attempts,receipts,usages,view.reference(ROUNDS,invocation).as_dict(),recovery_refs,reasoning_ref,formal_ref,
        view.get(ROUNDS,invocation).get('dialogue_context'))
    dossiers=[view.read_object(r) for r in batch.audit_refs if r.kind=='research_artifact' and r.object_schema==rebuilt.dossier['schema_version'] and r.sha256 in result['output_artifact_sha256']]
    if dossiers!=[rebuilt.dossier] or any(digest(r) not in result['output_artifact_sha256'] for r in receipts):
        raise StateStoreError('Staged scientific dossier differs from original responses and receipts.')
    return rebuilt
