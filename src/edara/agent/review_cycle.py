"""Prospective cycle authority, exact round freezes and bounded delivery attempts."""
from copy import deepcopy
import json
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, CommitBatch, StateUpdate
from .skill_contracts import canonical_sha256 as digest
from . import proposal_review_staged as staged

POLICIES = 'review_cycle_authorizations'
ROUNDS = 'review_cycle_rounds'
SCHEMA = 'edara.review-cycle-authorization/v1'
DIALOGUE_SCHEMA = 'edara.review-cycle-authorization/v2'
ROUND_SCHEMA = 'edara.review-cycle-round/v1'
UTF8_ROUND_SCHEMA = 'edara.review-cycle-round/v2'
EXPLICIT_ROUND_SCHEMA = 'edara.review-cycle-round/v3'
SEMANTIC_ROUND_SCHEMA = 'edara.review-cycle-round/v4'
DIALOGUE_ROUND_SCHEMA = 'edara.review-cycle-round/v5'
RUBRICS_ROUND_SCHEMA = 'edara.review-cycle-round/v6'
from .review_output_contract import CONTRACT as OUTPUT_CONTRACT
from edara.llm.request_wire import ASCII_JSON, UTF8_JSON, encode_request_payload


def round_wire_encoding(row):
    schema = row.get('schema_version', ROUND_SCHEMA)
    if schema == ROUND_SCHEMA:
        return ASCII_JSON
    if schema not in {UTF8_ROUND_SCHEMA,EXPLICIT_ROUND_SCHEMA,SEMANTIC_ROUND_SCHEMA,DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA} or row.get('request_wire_encoding') != UTF8_JSON:
        raise StateStoreError('Review round wire encoding differs.')
    return UTF8_JSON

POLICY = dict(implementation='proposal-review/v8', unit_output=16384,
    final_output=32768, unit_timeout=900, final_timeout=1800,
    stream=True, variants=['default','conditional_recovery'], transport_replacements=1,
    recovery_categories=['final_missing','format_invalid','truncated'], until='design_ready', subject_calls=0)


def semantic_spec(grant):
    from .review_semantics import CONTRACT, SCHEMA, IMPLEMENTATION
    return dict(implementation=IMPLEMENTATION, output_contract=CONTRACT, dossier_schema=SCHEMA,
        audit_version='staged-source-replay/v2', classification_version='sourced-limitations/v1',
        unit_parameters=parameters(grant, 'question', 'default'),
        final_parameters=parameters(grant, 'final', 'default'),
        unit_timeout=900, final_timeout=1800, transport_replacements=1,
        recovery=dict({'format_invalid': 'repair', 'truncated': 'repair'},
            **({'final_missing': 'low'} if 'glm' in grant.get('reviewer_identity', {}).get('model_id', '').lower() else {})),
        max_deliveries=2, cost_multiplier=4)


def dialogue_spec(grant, *, rubrics=False):
    if rubrics:
        from .proposal_rubrics_review import CONTRACT, SCHEMA, IMPLEMENTATION
    else:
        from .proposal_final_adjudication import CONTRACT, SCHEMA, IMPLEMENTATION
    return dict(semantic_spec(grant), implementation=IMPLEMENTATION, output_contract=CONTRACT,
        dossier_schema=SCHEMA, audit_version='staged-source-replay/v3', classification_version='final-limitations/v2')


def current(view):
    rows = view.references(POLICIES)
    if len(rows) > 1: raise StateStoreError('Ambiguous review cycle authority.')
    return None if not rows else view.read_object(rows[0][1])


def permits_closure(view, closure):
    row = current(view)
    if row is None: return False
    if closure.get('schema_version') in {'edara.review-round-closure/v1','edara.review-round-closure/v2'}:
        ref=view.reference('review_round_closures',closure['invocation_id'])
        return ref is not None and closure['review_policy_ref']==view.reference(POLICIES,'current').as_dict()
    ref = view.reference('review_trial_closures', closure['invocation_id'])
    return ref is not None and ref.as_dict() in row['closure_refs']


def facts(view):
    from .review_trial_closure import records, matching_revision
    from .model_budget_state import read_model_authorization
    from .work_continuation import _config
    control = view.get('run_control','current')
    if current(view) is not None or control is None or control['status'] != 'paused' or view.references('subject_calls'):
        raise StateStoreError('Cycle authority requires an ungranted paused original run with zero Subject.')
    rows = records(view)
    if not rows: raise StateStoreError('Cycle requires its immutable failed-trial closure and scientific revision.')
    revisions = []
    for row in rows:
        request = matching_revision(view,row)
        if request is None: raise StateStoreError('Cycle cannot replace the required scientific revision.')
        revisions.append(view.reference('revision_requests',request['request_id']).as_dict())
    config = _config(view)
    reviewer = read_model_authorization(view)['roles']['scientific_reviewer']
    if reviewer['request_output_token_bound'] < POLICY['final_output']:
        raise StateStoreError('Reviewer cannot fit the synthesis output envelope.')
    return dict(policy=deepcopy(POLICY), closure_refs=[view.reference('review_trial_closures',r['invocation_id']).as_dict() for r in rows],
        revision_refs=revisions, reviewer_identity=reviewer['identity'], campaign=config['campaign'],
        original_parameters=config['roles']['scientific_reviewer']['parameters'])


def prospective_facts(view, invocation_id):
    """New dialogue authority is prospective; old failed-trial grants stay untouched."""
    from .scientific_dialogue import enabled
    from .model_budget_state import read_model_authorization
    from .work_continuation import _config
    prepared=view.get('skill_invocations',invocation_id)
    if (current(view) is not None or not prepared or not enabled(view)
            or prepared['invocation']['capability_id']!='proposal.design.review'
            or prepared['skill_spec']['skill_version'] not in {'v5','v6'}
            or not enabled(view.at(StateRef.parse(prepared['invocation']['source_state_ref'])))
            or view.references('subject_calls') or view.reference('executions',invocation_id)):
        raise StateStoreError('New Review cycle needs an authorized prospective independent invocation.')
    if any(view.read_object(ObjectRef.parse(view.read_object(ref)['request_ref']))['operation_id'].startswith(invocation_id+':model:')
            for _,ref in view.references('model_calls')):
        raise StateStoreError('Prospective Review authority cannot replace an existing delivery.')
    root=view.get('task','root')
    if not root['permission_ceiling'].get('model_calls'):
        raise StateStoreError('Review dialogue cannot expand model-call permission.')
    reviewer=read_model_authorization(view)['roles']['scientific_reviewer']
    if reviewer['request_output_token_bound']<POLICY['final_output']:
        raise StateStoreError('Reviewer cannot fit the authorized final synthesis envelope.')
    config=_config(view)
    return dict(policy=deepcopy(POLICY),closure_refs=[],revision_refs=[],invocation_id=invocation_id,
        prepared_ref=view.reference('skill_invocations',invocation_id).as_dict(),
        reviewer_identity=reviewer['identity'],campaign=config['campaign'],
        original_parameters=config['roles']['scientific_reviewer']['parameters'])


def ensure_prospective(model):
    """Freeze new-task authority once; complete rounds still fund every real delivery."""
    store=model.transport.journal.store;view=store.view();invocation=model._operation_prefix
    if current(view) is not None:return
    from .scientific_dialogue import final_review_context
    if final_review_context(view,invocation) is None:return
    from .work_continuation import budget_evidence,check_money
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    base=prospective_facts(view,invocation);evidence=budget_evidence(view)
    evidence_ref=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(evidence))
    row=dict(base,schema_version=DIALOGUE_SCHEMA,source_state_ref=view.state_ref.as_dict(),
        money=check_money(view,evidence,0),paid_work_requires_round=True,
        budget_evidence_ref=evidence_ref.as_dict(),reason='Prospective scientific dialogue final Review.',
        created_at=view.get('skill_invocations',invocation)['invocation']['created_at'])
    ref=store.put_object('review_cycle_authorization',row)
    store.commit(view.state_ref,CommitBatch((StateUpdate(POLICIES,'current',ref),),
        audit_refs=(ref,evidence_ref),reason='prospective_review_cycle_authorized'))


def preview(view):
    from .work_continuation import budget_evidence, check_money
    # This enables the loop, not paid work: every round separately preflights its full envelope.
    return dict(source_state_ref=view.state_ref.as_dict(), **facts(view),
        money=check_money(view,budget_evidence(view),0), paid_work_requires_round=True)


def apply(store, report, *, reason, created_at):
    from .work_continuation import budget_evidence
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    if report != preview(store.view()) or not isinstance(reason,str) or not reason.strip():
        raise StateStoreError('Review cycle preview changed or reason absent.')
    evidence = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(budget_evidence(store.view())))
    row = dict(report,schema_version=SCHEMA,budget_evidence_ref=evidence.as_dict(),reason=reason,created_at=created_at)
    ref = store.put_object('review_cycle_authorization',row)
    store.commit(store.head(),CommitBatch((StateUpdate(POLICIES,'current',ref),),audit_refs=(ref,evidence),reason='review_cycle_authorized'))
    return dict(state_ref=store.head().as_dict(),authorization_ref=ref.as_dict(),paid_work_requires_round=True)


def validate(value):
    if (not isinstance(value,dict) or value.get('schema_version') not in {SCHEMA,DIALOGUE_SCHEMA}
            or digest(value.get('policy')) != digest(POLICY) or value.get('paid_work_requires_round') is not True):
        raise StateStoreError('Invalid bounded review cycle authority.')
    StateRef.parse(value['source_state_ref'])
    for ref in [*value['closure_refs'],*value['revision_refs'],value['budget_evidence_ref']]: ObjectRef.parse(ref)
    if value['schema_version']==DIALOGUE_SCHEMA:
        ObjectRef.parse(value['prepared_ref'])
        if not isinstance(value['invocation_id'],str) or not value['invocation_id']:
            raise StateStoreError('Prospective cycle lacks its invocation.')
    return value


def dependency_refs(view, node_id):
    """Freeze every verified ancestor, preserving scientific dependency boundaries."""
    refs = {}; visiting = {node_id}
    def visit(key):
        if key in visiting: raise StateStoreError('Review dependency graph contains a cycle.')
        if key in refs: return
        ref = view.reference('plan_nodes', key)
        row = None if ref is None else view.read_object(ref)
        if row is None or row['node']['state'] != 'verified':
            raise StateStoreError('Review has an invalid recursive dependency.')
        visiting.add(key)
        for parent in row['node']['dependencies']: visit(parent)
        visiting.remove(key); refs[key] = ref.as_dict()
    for key in view.get('plan_nodes', node_id)['node']['dependencies']: visit(key)
    return refs


def unresolved_before_review(view, prepared):
    from .research_revision import pending_requests, review_consumer_request
    pending = pending_requests(view)
    if not pending: return []
    invocation = prepared['invocation']
    consumer = review_consumer_request(view, invocation['plan_node_id'])
    # The existing explicit consumer completes this revision through its Review.
    # It does not waive an unrelated revision or a missing redesigned experiment.
    if consumer is not None and consumer['consumer']['inputs'] == invocation['inputs']:
        return [r for r in pending if r['request_id'] != consumer['request_id']]
    return pending


def funded_round(view, evidence, bounds, semantics=None):
    from .work_continuation import check_money
    from .model_budget_state import read_model_authorization
    from edara.llm.budget import LLMBudgetError
    maximum = read_model_authorization(view)['roles']['scientific_reviewer']['request_input_token_bound']
    if any(type(n) is not int or not 0 < n <= maximum for n in bounds.values()):
        raise StateStoreError('Review envelope exceeds its original input capacity.')
    available = check_money(view, evidence, 0)
    needed = round_cost(view, bounds, semantics)
    if needed > available['remaining_microusd']:
        raise LLMBudgetError('budget_exhausted', 'Complete review round including recovery exceeds campaign funds.', limit='cost')
    return check_money(view, evidence, needed)


def round_facts(view, invocation_id):
    from .proposal_review_v3 import saved_full_inputs
    grant = current(view); prepared = view.get('skill_invocations',invocation_id)
    if (not grant or not prepared or prepared['invocation']['capability_id'] != 'proposal.design.review'
            or prepared['skill_spec']['skill_version'] not in {'v5','v6'} or unresolved_before_review(view,prepared)
            or view.references('subject_calls') or view.reference('executions',invocation_id)):
        raise StateStoreError('Review round requires current completed revision and an unexecuted independent Review.')
    from .review_trial_closure import closed
    if closed(view,invocation_id) or view.get('review_handoffs',invocation_id):
        raise StateStoreError('A consumed one-shot cannot be converted to a new cycle round.')
    if view.get(ROUNDS,invocation_id) is None and any(
            view.read_object(ObjectRef.parse(view.read_object(ref)['request_ref']))['operation_id'].startswith(invocation_id + ':model:')
            for _,ref in view.references('model_calls')):
        raise StateStoreError('A new cycle round cannot replace an existing unclosed Review attempt.')
    from .scientific_dialogue import enabled
    if enabled(view):
        from .proposal_final_adjudication import terminal_review
        if terminal_review(view, prepared['invocation']['inputs']) is not None:
            raise StateStoreError('An unchanged terminal scientific rejection cannot reopen a paid Review.')
    frozen = saved_full_inputs(view,invocation_id)
    if frozen is None: raise StateStoreError('Round requires frozen full scientific inputs.')
    if view.get(ROUNDS,invocation_id) is None: require_changed_experiment(view,frozen)
    node = view.get('plan_nodes',prepared['invocation']['plan_node_id'])['node']
    if node['state'] != 'ready': raise StateStoreError('Review inputs are no longer ready.')
    dependencies=dependency_refs(view,prepared['invocation']['plan_node_id'])
    return dict(invocation_id=invocation_id,authorization_ref=view.reference(POLICIES,'current').as_dict(),
        prepared_ref=view.reference('skill_invocations',invocation_id).as_dict(),
        snapshot_ref=view.reference('review_input_snapshots',invocation_id).as_dict(),
        frozen_inputs_sha256=digest(frozen),questions=staged.readable.questions(frozen),dependencies=dependencies)


def require_changed_experiment(view,frozen):
    for _,ref in view.references('review_round_closures'):
        closure=view.read_object(ref)
        if (closure['schema_version']=='edara.review-round-closure/v2'
                and closure['preflight']['experiment_sha256']==digest(frozen['experiment'])):
            raise StateStoreError('An unchanged experiment cannot reopen a preflight-closed Review.')


def round_cost(view, bounds, semantics=None):
    from .work_continuation import _config
    from .model_budget_state import read_model_authorization
    from edara.llm.budget import _priced_microusd
    role=read_model_authorization(view)['roles']['scientific_reviewer']
    price=next(p for p in _config(view)['billing_policy']['pricing'] if p['base_url']==role['base_url'] and p['model']==role['identity']['model_id'])
    # Two output strategies, each with at most one diagnosed transport replacement.
    multiplier = 4 if semantics is None else semantics['cost_multiplier']
    return sum(multiplier*(_priced_microusd(b,price['input_microusd_per_million_tokens'])+
        _priced_microusd((32768 if phase=='final' else 16384) if semantics is None else
            semantics['final_parameters' if phase=='final' else 'unit_parameters']['max_tokens'],
            price['output_microusd_per_million_tokens'])) for phase,b in bounds.items())


def freeze_round(model, inputs):
    from .work_continuation import budget_evidence, check_money
    from .model_budget_state import read_model_authorization
    from .task_state import CAPSULE_SCHEMA
    from .contracts import canonical_json_bytes
    store=model.transport.journal.store; view=store.view(); invocation=model._operation_prefix
    existing=view.get(ROUNDS,invocation)
    if existing:
        if existing['frozen_inputs_sha256']!=digest(inputs): raise StateStoreError('Saved round has different scientific materials.')
        return existing
    base=round_facts(view,invocation)
    from .resume_state import continuation_enabled
    from .scientific_dialogue import final_review_context
    dialogue=final_review_context(view,invocation)
    semantics=(dialogue_spec(current(view), rubrics='proposal_rubrics' in inputs) if dialogue is not None else
        semantic_spec(current(view)) if continuation_enabled(view) else None)
    bounds={}
    for q in base['questions']:
        from .review_output_contract import messages as explicit_messages
        if semantics is not None:
            from .review_semantics import messages as explicit_messages
        if dialogue is not None:
            if 'proposal_rubrics' in inputs:
                from .proposal_rubrics_review import messages as dialogue_messages
            else:
                from .proposal_final_adjudication import messages as dialogue_messages
            msg=dialogue_messages(inputs,q['question_id'],dialogue_context=dialogue)
        else:
            msg=explicit_messages(inputs,q['question_id'])
        from .research_revision import revision_system
        from .evidence_need_context import model_system
        system=revision_system(view,invocation,msg['system'],role='scientific_reviewer')
        system=model_system(store,view.get('skill_invocations',invocation),system)
        context=model.context_factory(store.view(),role='scientific_reviewer',system=system,prompt=msg['prompt'],identity=model.transport.identity)
        params=parameters(current(store.view()),q['question_id'],'default')
        payload=model.transport.client._build_payload(context['messages'],max_tokens=params['max_tokens'],temperature=params['temperature'],json_mode=True,request_options_override=params['request_options'])
        bounds[q['question_id']]=len(encode_request_payload(payload,UTF8_JSON))+1024+8192
    role=read_model_authorization(store.view())['roles']['scientific_reviewer']
    bounds['final']=role['request_input_token_bound']
    if any(type(b) is not int or b>role['request_input_token_bound'] for b in bounds.values()):
        raise StateStoreError('Complete review input exceeds its original model capacity.')
    view=store.view(); base=round_facts(view,invocation)
    evidence=budget_evidence(view); money=funded_round(view,evidence,bounds,semantics)
    evidence_ref=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(evidence))
    row=dict(base,schema_version=EXPLICIT_ROUND_SCHEMA,output_contract=OUTPUT_CONTRACT,request_wire_encoding=UTF8_JSON,source_state_ref=store.head().as_dict(),input_bounds=bounds,money=money,budget_evidence_ref=evidence_ref.as_dict())
    if semantics is not None:
        row.update(schema_version=SEMANTIC_ROUND_SCHEMA, output_contract=semantics['output_contract'], semantics=semantics)
    if dialogue is not None:
        row.update(schema_version=RUBRICS_ROUND_SCHEMA if 'proposal_rubrics' in inputs else DIALOGUE_ROUND_SCHEMA, dialogue_context=dialogue)
    ref=store.put_object('review_cycle_round',row)
    store.commit(store.head(),CommitBatch((StateUpdate(ROUNDS,invocation,ref),),audit_refs=(ref,evidence_ref),reason='complete_review_round_frozen'))
    return row


def validate_round(value):
    if not isinstance(value,dict) or value.get('schema_version') not in {ROUND_SCHEMA,UTF8_ROUND_SCHEMA,EXPLICIT_ROUND_SCHEMA,SEMANTIC_ROUND_SCHEMA,DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA}:
        raise StateStoreError('Invalid review round.')
    expected_fields={'schema_version','source_state_ref','invocation_id','authorization_ref','prepared_ref','snapshot_ref','frozen_inputs_sha256','questions','dependencies','input_bounds','money','budget_evidence_ref'}
    if value['schema_version']!=ROUND_SCHEMA: expected_fields.add('request_wire_encoding')
    if value['schema_version']==EXPLICIT_ROUND_SCHEMA:
        expected_fields.add('output_contract')
        if value.get('output_contract')!=OUTPUT_CONTRACT: raise StateStoreError('Review output contract differs.')
    if value['schema_version']==SEMANTIC_ROUND_SCHEMA:
        from .review_semantics import CONTRACT
        expected_fields.update({'output_contract', 'semantics'})
        if value.get('output_contract') != CONTRACT or value.get('semantics', {}).get('output_contract') != CONTRACT:
            raise StateStoreError('Review semantic contract differs.')
    if value['schema_version'] in {DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA}:
        if value['schema_version']==RUBRICS_ROUND_SCHEMA:
            from .proposal_rubrics_review import CONTRACT, validate_context
        else:
            from .proposal_final_adjudication import CONTRACT, validate_context
        expected_fields.update({'output_contract', 'semantics', 'dialogue_context'})
        if value.get('output_contract') != CONTRACT or value.get('semantics', {}).get('output_contract') != CONTRACT:
            raise StateStoreError('Final Review dialogue contract differs.')
        validate_context(value.get('dialogue_context'))
    round_wire_encoding(value)
    if set(value)!=expected_fields: raise StateStoreError('Review round fields differ.')
    phases=[q['question_id'] for q in value['questions']]+['final']
    if (set(value['input_bounds'])!=set(phases) or len(set(phases))!=len(phases)
            or any(type(b) is not int or b<=0 for b in value['input_bounds'].values())):
        raise StateStoreError('Review round lost a complete bounded phase.')
    for key in ('prepared_ref','snapshot_ref','authorization_ref','budget_evidence_ref'): ObjectRef.parse(value[key])
    StateRef.parse(value['source_state_ref'])
    return value


def parameters(grant, phase, variant):
    result=deepcopy(grant['original_parameters'])
    result['max_tokens']=32768 if phase=='final' else 16384
    result['request_options']['stream']=True
    if variant=='low': result['request_options']['reasoning_effort']='low'
    elif variant not in {'default','repair'}: raise StateStoreError('Unapproved review response strategy.')
    return result


def for_operation(view, operation):
    invocation,sep,suffix=operation.partition(':model:scientific_reviewer:cycle:')
    if not sep: return None
    parts=suffix.split(':')
    if len(parts)!=2: raise StateStoreError('Invalid staged operation identity.')
    phase,variant=parts; row=view.get(ROUNDS,invocation)
    if not row or phase not in row['input_bounds']: raise StateStoreError('Staged request has no complete funded round.')
    grant=view.read_object(ObjectRef.parse(row['authorization_ref']))
    from .review_citation_recovery import current as citation_recovery, VARIANT
    recovery = citation_recovery(view,invocation,phase) if variant == VARIANT else None
    if variant == VARIANT and recovery is None: raise StateStoreError('Cited recovery lacks its exact grant.')
    from .review_reasoning_recovery import current as reasoning_policy, VARIANT as REASONING_VARIANT
    reasoning=reasoning_policy(view,invocation) if variant==REASONING_VARIANT else None
    if variant==REASONING_VARIANT and (not reasoning or phase not in reasoning['remaining_phases']):
        raise StateStoreError('Reasoning strategy lacks its exact round policy.')
    from .review_formal_recovery import current as formal_policy, VARIANT as FORMAL_VARIANT
    formal=formal_policy(view,invocation) if variant==FORMAL_VARIANT else None
    if variant==FORMAL_VARIANT and (not formal or phase not in formal['remaining_phases']):
        raise StateStoreError('Formal strategy lacks its exact round policy.')
    semantics=row.get('semantics')
    if semantics is not None:
        if variant not in {'default','low','repair'}:
            raise StateStoreError('New review rounds cannot inherit historical special recovery grants.')
        if variant=='low' and semantics['recovery'].get('final_missing')!='low':
            raise StateStoreError('This frozen reviewer has no authorized low strategy.')
        params=deepcopy(semantics['final_parameters' if phase=='final' else 'unit_parameters'])
        if variant=='low': params['request_options']['reasoning_effort']='low'
        return dict(round=row, phase=phase, variant=variant, parameters=params,
            transport_replacements=semantics['transport_replacements'], input_bound=row['input_bounds'][phase],
            request_wire_encoding=round_wire_encoding(row),
            response_timeout_seconds=semantics['final_timeout' if phase=='final' else 'unit_timeout'])
    return dict(round=row,phase=phase,variant=variant,parameters=parameters(grant,phase,'low' if recovery or reasoning or formal else variant),
        transport_replacements=0 if recovery or reasoning or formal else 1,
        input_bound=formal['input_bounds'][phase] if formal else recovery['input_bound'] if recovery else row['input_bounds'][phase],request_wire_encoding=round_wire_encoding(row),
        response_timeout_seconds=1800 if phase=='final' else 900)


def for_call(view,call):
    return for_operation(view,view.read_object(ObjectRef.parse(call['request_ref']))['operation_id'])


def transport_allowed(view, call, index, spec=None):
    spec = spec or for_call(view, call)
    if index != 1 or spec['transport_replacements'] != 1:
        return False
    if spec['round'].get('semantics') is None:
        return True
    # A field repair belongs to the default strategy; it cannot acquire a
    # second transport allowance merely by changing its formal operation.
    operation = view.read_object(ObjectRef.parse(call['request_ref']))['operation_id']
    prefix = operation.rsplit(':', 1)[0] + ':'
    family = {'default', 'repair'} if spec['variant'] in {'default', 'repair'} else {'low'}
    for _, ref in view.references('model_calls'):
        previous = view.read_object(ref)
        if not previous.get('retry'):
            continue
        prior = view.read_object(ObjectRef.parse(previous['request_ref']))['operation_id']
        if prior != operation and prior.startswith(prefix) and prior.removeprefix(prefix) in family:
            return False
    return True


def validate_transition(view,batch):
    from .work_continuation import check_money
    for u in batch.updates:
        if u.collection==POLICIES:
            row=validate(view.read_object(u.value))
            base=prospective_facts(view,row['invocation_id']) if row['schema_version']==DIALOGUE_SCHEMA else facts(view)
            evidence=json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
            fields=set(base)|{'schema_version','source_state_ref','money','paid_work_requires_round','budget_evidence_ref','reason','created_at'}
            if (len(batch.updates)!=1 or u.key!='current' or set(row)!=fields or row['source_state_ref']!=view.state_ref.as_dict()
                    or any(digest(row[k])!=digest(v) for k,v in base.items()) or row['money']!=check_money(view,evidence,0)):
                raise StateStoreError('Cycle authority differs from its exact paused source and campaign.')
        elif u.collection==ROUNDS:
            row=validate_round(view.read_object(u.value)); base=round_facts(view,u.key)
            evidence=json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
            if row.get('semantics') is not None:
                grant=view.read_object(ObjectRef.parse(row['authorization_ref']))
                spec=dialogue_spec(grant, rubrics=row['schema_version']==RUBRICS_ROUND_SCHEMA) if row['schema_version'] in {DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA} else semantic_spec(grant)
                if row['semantics'] != spec:
                    raise StateStoreError('Frozen semantics exceed the registered authorized round.')
            if row['schema_version'] in {DIALOGUE_ROUND_SCHEMA,RUBRICS_ROUND_SCHEMA}:
                from .scientific_dialogue import final_review_context
                if row['dialogue_context'] != final_review_context(view,u.key):
                    raise StateStoreError('Final dialogue lost its exact source-bound Reviewer and author history.')
            if (view.reference(ROUNDS,u.key) or len(batch.updates)!=1 or row['source_state_ref']!=view.state_ref.as_dict()
                    or any(digest(row[k])!=digest(v) for k,v in base.items())
                    or row['money']!=funded_round(view,evidence,row['input_bounds'],row.get('semantics'))):
                raise StateStoreError('Frozen round differs from actual dependencies or complete retry-inclusive funds.')
        elif u.collection=='model_calls':
            call=view.read_object(u.value); spec=for_call(view,call)
            if not spec: continue
            request=view.read_object(ObjectRef.parse(call['request_ref']))
            if request['parameters']!=spec['parameters'] or call.get('retry',{}).get('index',0)>spec['transport_replacements']:
                raise StateStoreError('Staged delivery changed parameters or exceeded bounded transport recovery.')
            if call.get('retry') and not transport_allowed(view, call, call['retry']['index'], spec):
                raise StateStoreError('Staged strategy already consumed its shared transport replacement.')
            if call['phase'] in {'prepared','dispatched'}:
                if view.references('subject_calls'): raise StateStoreError('Review cycle never authorizes Subject.')
                if view.reference('skill_invocations',spec['round']['invocation_id']).as_dict()!=spec['round']['prepared_ref']:
                    raise StateStoreError('Staged review invocation changed.')
                for key,ref in spec['round']['dependencies'].items():
                    if view.reference('plan_nodes',key).as_dict()!=ref: raise StateStoreError('Staged review dependency changed.')


CODECS=(ObjectCodec('review_cycle_authorization',SCHEMA,validate),
        ObjectCodec('review_cycle_authorization',DIALOGUE_SCHEMA,validate),
        ObjectCodec('review_cycle_round',ROUND_SCHEMA,validate_round),
        ObjectCodec('review_cycle_round',UTF8_ROUND_SCHEMA,validate_round),
        ObjectCodec('review_cycle_round',EXPLICIT_ROUND_SCHEMA,validate_round),
        ObjectCodec('review_cycle_round',SEMANTIC_ROUND_SCHEMA,validate_round),
        ObjectCodec('review_cycle_round',DIALOGUE_ROUND_SCHEMA,validate_round),
        ObjectCodec('review_cycle_round',RUBRICS_ROUND_SCHEMA,validate_round))
