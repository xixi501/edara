"""Reconstruct native measurement commits from bound model/container records.

Audit reads stored bytes and compares deterministic records. It never imports or
executes checker source, and never treats a returned 'valid' flag as authority.
"""
from __future__ import annotations

import hashlib
import json

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .grouped_measurements import (
    PLAN_SCHEMA, LEGACY_PLAN_SCHEMA, PLAN_REVIEW_SCHEMA, PARTITIONED_REVIEW_SCHEMA, CHECKER_SCHEMA, VERIFICATION_SCHEMA,
    REVISED_REVIEW_SCHEMA, CASE_REVIEW_SCHEMA, DIAGNOSTIC_CHECKER_SCHEMA,
    validate_measurement_plan, validate_measurement_review, validate_plan_card,
    check_raw_tables, compare_grouped_results, derive_verified_result, validate_review_coverage,
)
from .experiment_checker import (
    validate_checker, validate_verification, verification_input, calculation_queries,
    compare_known_answers, checker_output, checker_comparison,
)
from .measurement_skills import (
    PLAN_CAPABILITY, REVIEW_CAPABILITY, CHECKER_CAPABILITY, VERIFY_CAPABILITY,
    SYSTEM, model_inputs, request_definition, resource_and_adoption_context, review_parts, merge_review_parts,
)
from .research_memory import context_query
from .skill_contracts import canonical_sha256
from .store_v2 import ObjectRef, StateStoreError


def bound_read(view, batch):
    refs = {r.sha256: r for r in batch.audit_refs}
    def read(sha):
        ref = refs.get(sha) or view.reference('research_artifacts', sha)
        if ref is None:
            raise StateStoreError('Measurement object is outside the fixed input and current outputs.')
        return view.read_object(ref)
    return refs, read


def validate_request(view, request):
    from .output_format import validate_request as validate_format_request
    if validate_format_request(view,request):
        return
    operation = request['operation_id'].split(':model:', 1)[0]
    prepared = view.get('skill_invocations', operation)
    if prepared is None or prepared['invocation']['capability_id'] not in SYSTEM:
        return
    call = prepared['invocation']
    cap = call['capability_id']
    def read(sha):
        ref = view.reference('research_artifacts', sha)
        if ref is None:
            raise StateStoreError('Measurement request uses an uncommitted source.')
        return view.read_object(ref)
    inputs=model_inputs(cap, call, read,lambda sha:view.read_blob(view.reference('research_artifacts',sha)))
    if cap!=CHECKER_CAPABILITY:
        inputs.update(resource_and_adoption_context(view,call,read))
    part = None
    if cap == REVIEW_CAPABILITY and prepared['skill_spec']['skill_version'] in {'v3','v4','v5'}:
        ordinal = int(request['operation_id'].rsplit(':',1)[1])
        parts = review_parts(inputs)
        if ordinal >= len(parts):
            raise StateStoreError('Measurement review request has an extra part.')
        part = parts[ordinal]
    expected = request_definition(cap,inputs,review_part=part)
    actual = json.loads(context_query(request).split('\n<output_correction>\n', 1)[0])
    from .model_budget_state import read_model_authorization
    role = 'scientific_reviewer' if cap == REVIEW_CAPABILITY else 'proposer'
    if (request['messages'][0]['content'] != SYSTEM[cap] or actual != expected
            or request['model_identity'] != read_model_authorization(view)['roles'][role]['identity']):
        raise StateStoreError('Measurement request differs from its exact source-bound role and inputs.')
    if cap == CHECKER_CAPABILITY:
        context = view.read_object(ObjectRef.parse(request['context_ref']))
        if context['source_refs'] or context['required_ids']:
            raise StateStoreError('Independent checker request cannot retrieve research memory.')


def original_payload(view, call, batch=None):
    from .model_recovery import active_calls
    from .model_transport import read_provider_delivery, provider_response_content
    matches = []
    for _, record in active_calls(view):
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        from .output_format import is_format_operation
        if request['operation_id'].startswith(call['invocation_id']+':model:') and not is_format_operation(request['operation_id']):
            matches.append((record, request))
    reused = [] if batch is None else [view.read_object(u.value) for u in batch.updates
        if u.collection=='output_reuses' and view.read_object(u.value)['invocation_id']==call['invocation_id']]
    for reuse in reused:
        record = view.get('model_calls',reuse['call_id'])
        matches.append((record,view.read_object(ObjectRef.parse(record['request_ref']))))
    matches.sort(key=lambda pair:int(pair[1]['operation_id'].rsplit(':',1)[1]))
    prepared = view.get('skill_invocations',call['invocation_id'])
    checker_review=call['capability_id']=='experiment.checker.review'
    split = checker_review or call['capability_id']==REVIEW_CAPABILITY and prepared['skill_spec']['skill_version'] in {'v3','v4','v5'}
    if not matches or (not split and len(matches)!=1):
        raise StateStoreError('Measurement execution requires its saved original responses.')
    payloads, bindings = [], []
    from .output_composition import effective_payload
    for index,(record,request) in enumerate(matches):
        if (record['phase'] not in {'received','committed'}
                or (split and int(request['operation_id'].rsplit(':',1)[1])!=index)):
            raise StateStoreError('Measurement response sequence is incomplete or duplicated.')
        validate_request(view,request)
        response,_ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
            model_id=request['model_identity']['model_id'],usage=record['usage'],view=view)
        payloads.append(effective_payload(view,record['call_id'],() if batch is None else batch.audit_refs))
        bindings.append((request,hashlib.sha256(provider_response_content(response).encode()).hexdigest()))
    if checker_review:
        payload=payloads
    elif split:
        def read(sha):return view.read_object(view.reference('research_artifacts',sha))
        inputs=model_inputs(REVIEW_CAPABILITY,call,read,lambda sha:view.read_blob(view.reference('research_artifacts',sha)))
        payload=merge_review_parts(inputs,payloads)
    else:
        payload=payloads[0]
    return payload,bindings


def saved_operation(view, refs, execution, record, records, *, checker, plan, raw, queries, calculation_test=False):
    from .isolated_experiment import validate_collected_operation
    validate_collected_operation(record)
    manifest = verification_input(plan, raw, queries, calculation_test=calculation_test)
    expected_inputs = sorted([dict(path=p, sha256=hashlib.sha256(b).hexdigest(), size_bytes=len(b))
        for p, b in {**raw, 'verification-input.json': canonical_json_bytes(manifest)}.items()], key=lambda r: r['path'])
    binding = record['binding']
    if (binding['kind'] != 'verification' or binding['card_sha256'] != plan['execution_card_sha256']
            or binding['source_files'] != checker['files'] or binding['input_files'] != expected_inputs
            or binding['entrypoint'] != checker['entrypoint']
            or binding['arguments'] != ['--input', '/inputs/verification-input.json', '--output', '/outputs/recomputed.json']):
        raise StateStoreError('Verification execution differs from the frozen checker and allowed raw inputs.')
    from .exploration_design import frozen_resources
    from .task_state import read_task_root
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    if binding['image'] != config['exploration']['container']['image']:
        raise StateStoreError('Verification uses a different frozen container image.')
    declared = {r['path']: r for r in records}
    expected = {'stdout.log': dict(sha256=record['result']['stdout_sha256']),
                'stderr.log': dict(sha256=record['result']['stderr_sha256'])}
    expected.update({'outputs/'+r['path']: r for r in record['result']['output_files']})
    if set(declared) != set(expected) or len(records) != len(declared):
        raise StateStoreError('Verification omits or adds collected output files.')
    outputs = {}
    for path, item in expected.items():
        ref = ObjectRef.parse(declared[path]['object_ref'])
        if (ref.sha256 != item['sha256'] or ref.kind != 'experiment_file'
                or ref.sha256 not in execution['skill_result']['output_artifact_sha256'] or refs.get(ref.sha256) != ref
                or ('size_bytes' in item and ref.size_bytes != item['size_bytes'])):
            raise StateStoreError('Verification lacks its original collected bytes.')
        outputs[path] = view.read_blob(ref)
    return checker_output(record, {path.removeprefix('outputs/'): raw
        for path, raw in outputs.items() if path.startswith('outputs/')})


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection == 'model_requests':
            validate_request(view, view.read_object(update.value))
    protected = {PLAN_SCHEMA, LEGACY_PLAN_SCHEMA, PLAN_REVIEW_SCHEMA, PARTITIONED_REVIEW_SCHEMA, CHECKER_SCHEMA, VERIFICATION_SCHEMA,
                 REVISED_REVIEW_SCHEMA, CASE_REVIEW_SCHEMA, DIAGNOSTIC_CHECKER_SCHEMA,
                 'edara.experiment-implementation/v5','edara.experiment-result/v4','edara.experiment-verification/v2',
                 'edara.experiment-implementation/v3', 'edara.experiment-implementation/v4', 'edara.experiment-result/v3','edara.experiment-implementation-review/v2','edara.experiment-implementation-review/v3'}
    executions = [u for u in batch.updates if u.collection == 'executions']
    owners = {PLAN_CAPABILITY:{PLAN_SCHEMA:'measurement_plan_sha256'},
        REVIEW_CAPABILITY:{PLAN_REVIEW_SCHEMA:'measurement_review_sha256',PARTITIONED_REVIEW_SCHEMA:'measurement_review_sha256',REVISED_REVIEW_SCHEMA:'measurement_review_sha256',CASE_REVIEW_SCHEMA:'measurement_review_sha256'},
        CHECKER_CAPABILITY:{CHECKER_SCHEMA:'checker_sha256',DIAGNOSTIC_CHECKER_SCHEMA:'checker_sha256'},
        VERIFY_CAPABILITY:{VERIFICATION_SCHEMA:'verification_sha256','edara.experiment-verification/v2':'verification_sha256','edara.experiment-result/v3':'experiment_result_sha256','edara.experiment-result/v4':'experiment_result_sha256'},
        'experiment.code.generate':{'edara.experiment-implementation/v3':'implementation_sha256','edara.experiment-implementation/v4':'implementation_sha256','edara.experiment-implementation/v5':'implementation_sha256'},
        'experiment.implementation.review':{'edara.experiment-implementation-review/v2':'implementation_review_sha256','edara.experiment-implementation-review/v3':'implementation_review_sha256'},
        'experiment.run.local':{'edara.experiment-result/v3':'experiment_result_sha256','edara.experiment-result/v4':'experiment_result_sha256'}}
    claimed=set()
    for update in executions:
        execution=view.read_object(update.value)
        call=view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']
        if execution['skill_result']['status']=='completed':
            claimed.update((schema,execution['skill_result']['outputs'].get(key))
                           for schema,key in owners.get(call['capability_id'],{}).items())
    if any(u.collection=='research_artifacts' and u.value.object_schema in protected
           and (u.value.object_schema,u.value.sha256) not in claimed for u in batch.updates):
        raise StateStoreError('Measurement artifacts cannot bypass their native Skill output.')
    for update in executions:
        execution = view.read_object(update.value)
        if execution['skill_result']['status'] != 'completed':
            continue
        prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
        call, result = prepared['invocation'], execution['skill_result']
        cap = call['capability_id']
        if cap not in {*SYSTEM, VERIFY_CAPABILITY}:
            continue
        refs, read = bound_read(view, batch)
        from .experiment_continuation import reusable_measurement
        reused=reusable_measurement(view,call,read)
        if reused is not None:
            name,value,receipts=reused
            expected={name+'_sha256':canonical_sha256(value)}
            if name=='measurement_review':expected['accepted']=True
            if result['outputs']!=expected:
                raise StateStoreError('Reused measurement output differs from its accepted source.')
            for material in (value,*receipts):
                sha=canonical_sha256(material)
                if sha not in result['output_artifact_sha256'] or read(sha)!=material:
                    raise StateStoreError('Reused measurement omits original bytes or receipts.')
            if any(view.read_object(u.value)['phase']=='committed' for u in batch.updates if u.collection=='model_calls'):
                raise StateStoreError('Source measurement reuse cannot consume new model calls.')
            continue
        if cap in SYSTEM:
            payload, bindings = original_payload(view, call, batch)
            request,response_sha = bindings[-1]
            output_key = {PLAN_CAPABILITY: 'measurement_plan_sha256', REVIEW_CAPABILITY: 'measurement_review_sha256', CHECKER_CAPABILITY: 'checker_sha256'}[cap]
            actual = read(result['outputs'][output_key])
            receipt_key = 'reviewer_receipt_sha256' if cap == REVIEW_CAPABILITY else 'proposer_receipt_sha256'
            if (actual['source_state_ref'] != call['source_state_ref'] or actual['created_at'] != call['created_at']
                    or actual[receipt_key] not in result['output_artifact_sha256']):
                raise StateStoreError('Measurement execution omits its state or actual model receipt.')
            receipt = read(actual[receipt_key])
            from .model_transport import research_request_sha256
            if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
                    or receipt['response_sha256'] != response_sha):
                raise StateStoreError('Measurement receipt belongs to another request.')
            if cap==REVIEW_CAPABILITY and prepared['skill_spec']['skill_version'] in {'v3','v4','v5'}:
                parts=actual.get('part_receipt_sha256s',[])
                schema=CASE_REVIEW_SCHEMA if prepared['skill_spec']['skill_version']=='v5' else REVISED_REVIEW_SCHEMA if prepared['skill_spec']['skill_version']=='v4' else PARTITIONED_REVIEW_SCHEMA
                if actual['schema_version']!=schema or len(parts)!=len(bindings):
                    raise StateStoreError('Partitioned measurement review omits its actual receipts.')
                for sha,(part_request,part_response_sha) in zip(parts,bindings):
                    part_receipt=read(sha)
                    if (sha not in result['output_artifact_sha256']
                            or part_receipt['request_sha256']!=research_request_sha256(part_request['model_identity'],part_request['messages'])
                            or part_receipt['response_sha256']!=part_response_sha):
                        raise StateStoreError('Measurement part receipt differs from its actual response.')
        if cap == PLAN_CAPABILITY:
            validate_measurement_plan(actual)
            validate_plan_card(actual, read(call['inputs']['execution_card_sha256']))
            if prepared['skill_spec']['skill_version'] in {'v4','v5','v6'}:
                from .measurement_revision import validate_plan_revision
                inputs=model_inputs(cap,call,read,lambda sha:view.read_blob(refs.get(sha) or view.reference('research_artifacts',sha)))
                inputs.update(resource_and_adoption_context(view,call,read))
                validate_plan_revision(actual['payload'], inputs,
                    read_previous_origin=read if prepared['skill_spec']['skill_version'] in {'v5','v6'} else None)
            from .exploration_design import frozen_resources
            if (actual['payload'] != payload or actual['resource_summary_sha256'] != canonical_sha256(frozen_resources(view))
                    or any(actual[k] != call['inputs'][k] for k in ('execution_card_sha256','experiment_plan_sha256','method_sha256','design_origin_sha256'))):
                raise StateStoreError('Measurement plan differs from its actual proposer output and design.')
        elif cap == REVIEW_CAPABILITY:
            validate_measurement_review(actual)
            plan = read(call['inputs']['measurement_plan_sha256'])
            validate_review_coverage(actual,plan)
            revised=prepared['skill_spec']['skill_version'] in {'v4','v5'}
            if prepared['skill_spec']['skill_version']=='v5':
                from .experiment_qualification import validate_definition_review
                definition=validate_definition_review(read(call['inputs']['definition_review_sha256']))
                if (definition['verdict']!='accepted' or definition['measurement_plan_sha256']!=canonical_sha256(plan)
                        or definition['resource_preparation_sha256']!=call['inputs']['resource_preparation_sha256']
                        or actual['definition_review_sha256']!=call['inputs']['definition_review_sha256']
                        or actual['qualification_issue_sha256']!=(call['inputs']['qualification_issue_sha256'] if call['inputs']['qualification_issue_sha256']!='0'*64 else None)):
                    raise StateStoreError('Case review lacks its current accepted definition.')
            if revised:
                from .measurement_revision import part_sources
                inputs=model_inputs(cap,call,read,lambda sha:view.read_blob(refs.get(sha) or view.reference('research_artifacts',sha)))
                if (actual['part_sources']!=part_sources(inputs,actual['part_receipt_sha256s'])
                        or actual['resource_preparation_sha256']!=call['inputs']['resource_preparation_sha256']
                        or any(actual[k]!=(call['inputs'][source] if call['inputs'][source]!='0'*64 else None)
                               for k,source in [('previous_review_sha256','previous_review_sha256'),('failure_checker_sha256','failure_checker_sha256')])):
                    raise StateStoreError('Case review claims unrelated or fabricated inherited parts.')
            fields={'verdict','issues','validation_cases'} | ({'dispositions'} if revised else set())
            if (set(payload) != fields or any(actual[k] != v for k, v in payload.items())
                    or actual['reviewer_identity'] != request['model_identity']
                    or actual['measurement_plan_sha256'] != canonical_sha256(plan)
                    or actual['execution_card_sha256'] != plan['execution_card_sha256']
                    or actual['design_origin_sha256'] != plan['design_origin_sha256']
                    or result['outputs']['accepted'] != (actual['verdict'] == 'accepted')):
                raise StateStoreError('Measurement acceptance differs from the saved independent review.')
        elif cap == CHECKER_CAPABILITY:
            validate_checker(actual)
            expected_schema=DIAGNOSTIC_CHECKER_SCHEMA if prepared['skill_spec']['skill_version'] in {'v3','v4'} else CHECKER_SCHEMA
            if actual['schema_version']!=expected_schema:
                raise StateStoreError('Checker version differs from its frozen Skill.')
            plan = read(call['inputs']['measurement_plan_sha256'])
            review = read(call['inputs']['measurement_review_sha256'])
            if (actual['measurement_plan_sha256'] != canonical_sha256(plan) or actual['measurement_review_sha256'] != canonical_sha256(review)
                    or review['verdict'] != 'accepted' or review['measurement_plan_sha256'] != canonical_sha256(plan)
                    or actual['entrypoint'] != payload['entrypoint'] or actual['summary'] != payload['summary']):
                raise StateStoreError('Independent checker differs from the actual generation or accepted plan.')
            source = {r['path']: r['content'].encode('utf-8') for r in payload['files']}
            if len(source) != len(actual['source_artifacts']):
                raise StateStoreError('Checker source output count differs.')
            for row in actual['source_artifacts']:
                ref = ObjectRef.parse(row['object_ref'])
                if refs.get(ref.sha256) != ref or view.read_blob(ref) != source.get(row['path']) or ref.sha256 not in result['output_artifact_sha256']:
                    raise StateStoreError('Checker source bytes differ from the saved model response.')
            cases = review['validation_cases']
            if len(cases) != len(actual['validation_runs']):
                raise StateStoreError('Checker omits a required known-answer case.')
            for index, (case, run) in enumerate(zip(cases, actual['validation_runs'])):
                if run['case_id'] != case['case_id']:
                    raise StateStoreError('Checker known-answer case identity differs.')
                if run['operation']['binding']['operation_id'] != call['invocation_id']+':known-answer:'+str(index):
                    raise StateStoreError('Checker operation belongs to another generation.')
                rows, errors = saved_operation(view, refs, execution, run['operation'], run['records'],
                    checker=actual, plan=plan, raw={r['path']: r['content'].encode() for r in case['raw_files']},
                    queries=calculation_queries(plan, answers=case['expected_measurements']), calculation_test=True)
                if run['comparison'] != checker_comparison(actual,plan,case,rows,errors):
                    raise StateStoreError('Checker claims a different known-answer test result.')
            if result['outputs']['checks_passed'] != all(r['comparison']['valid'] for r in actual['validation_runs']):
                raise StateStoreError('Checker readiness differs from its actual tests.')
        elif cap == VERIFY_CAPABILITY:
            actual = validate_verification(read(result['outputs']['verification_sha256']))
            original = read(call['inputs']['experiment_result_sha256'])
            attempt = read(original['attempt_sha256'])
            implementation = read(attempt['implementation_sha256'])
            checker = read(call['inputs']['checker_sha256'])
            separated=prepared['skill_spec']['skill_version']=='v2'
            review = read(attempt['implementation_review_sha256'] if separated else call['inputs']['implementation_review_sha256'])
            plan = read(implementation['measurement_plan_sha256'])
            if separated:
                from .experiment_qualification import validate_collection_qualification,validate_checker_review
                validate_collection_qualification(implementation,review,read)
                qualification=validate_checker_review(read(call['inputs']['checker_review_sha256']))
                if (qualification['verdict']!='accepted' or qualification['checker_sha256']!=canonical_sha256(checker)
                        or qualification['definition_review_sha256']!=implementation['definition_review_sha256']
                        or actual['schema_version']!='edara.experiment-verification/v2'
                        or actual['checker_review_sha256']!=canonical_sha256(qualification)):
                    raise StateStoreError('Verification uses an unrelated checker qualification.')
            elif (review['verdict']!='accepted' or review['implementation_sha256']!=canonical_sha256(implementation)
                    or review.get('checker_sha256')!=canonical_sha256(checker)
                    or review.get('original_result_sha256') not in {'0'*64,canonical_sha256(original)}
                    or checker['measurement_plan_sha256']!=canonical_sha256(plan)):
                raise StateStoreError('Verification lacks its accepted and source-bound checker review.')
            if (actual['source_state_ref'] != call['source_state_ref'] or actual['original_result_sha256'] != canonical_sha256(original)
                    or actual['operation']['binding']['operation_id'] != call['invocation_id']
                    or actual['created_at'] != actual['operation']['finished_at']
                    or actual['implementation_sha256'] != canonical_sha256(implementation)
                    or actual['implementation_review_sha256'] != canonical_sha256(review)
                    or actual['checker_sha256'] != canonical_sha256(checker) or actual['measurement_plan_sha256'] != canonical_sha256(plan)):
                raise StateStoreError('Verification binds a different experiment, checker or plan.')
            declared = {t['path'] for t in plan['payload']['raw_tables']}
            raw = {r['path']: view.read_blob(ObjectRef.parse(r['object_ref'])) for r in original['raw_artifacts'] if r['path'] in declared}
            rows, errors = saved_operation(view, refs, execution, actual['operation'], actual['records'],
                checker=checker, plan=plan, raw=raw, queries=calculation_queries(plan))
            expected = compare_grouped_results(plan['payload'], original['measurements'], rows,
                raw_errors=[*check_raw_tables(plan['payload'], raw), *errors])
            if separated and (actual['input_diagnostics']!=check_raw_tables(plan['payload'],raw) or actual['output_diagnostics']!=errors):
                raise StateStoreError('Verification altered the input or checker failure diagnostics.')
            if actual['comparison'] != expected or actual['recomputed'] != rows:
                raise StateStoreError('Verification comparison differs from its original isolated output.')
            expected_result = derive_verified_result(original, actual, source_state_ref=call['source_state_ref'])
            if read(result['outputs']['experiment_result_sha256']) != expected_result or result['outputs']['verified'] != (expected_result['execution_validity']=='valid'):
                raise StateStoreError('Verified result differs from its original data and comparison.')
