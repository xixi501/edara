"""Retain an exhausted incomplete review and hand valid feedback to native revision."""
import json
from .store_v2 import CommitBatch,ObjectCodec,ObjectRef,StateRef,StateStoreError,StateUpdate
from .skill_contracts import canonical_sha256 as digest

COLLECTION='review_round_closures'
SCHEMA='edara.review-round-closure/v1'
PREVIEW='edara.review-round-closure-preview/v1'
DISPOSITION='exhausted_incomplete_round_requires_revision'
PREFLIGHT_SCHEMA='edara.review-round-closure/v2'
PREFLIGHT_PREVIEW='edara.review-round-closure-preview/v2'


def facts(view,invocation,*,preflight=False):
    from . import review_cycle as cycle,proposal_review_staged as staged
    from .proposal_review_v3 import saved_full_inputs
    from .review_trial_closure import closed
    from .turn_state import pending_turn
    from .model_recovery import active_calls
    control=view.get('run_control','current');round_row=view.get(cycle.ROUNDS,invocation)
    if (closed(view,invocation) or not round_row or not cycle.current(view) or not control
            or control['status']!='paused' or control['reason_code']!='model_output_invalid'
            or view.references('subject_calls') or view.reference('executions',invocation)):
        raise StateStoreError('Round closure requires an exhausted paused unclosed original review with zero Subject.')
    base=cycle.round_facts(view,invocation)
    if any(round_row[k]!=base[k] for k in base):raise StateStoreError('Round closure lost frozen sources or dependencies.')
    prepared_ref=view.reference('skill_invocations',invocation);prepared=view.read_object(prepared_ref)
    turn=pending_turn(view)
    if (not turn or view.reference('turn_invocations',turn['turn_id'])!=prepared_ref
            or turn['selected_action']['action_type']!='execute_skill'
            or turn['selected_action']['plan_node_id']!=prepared['invocation']['plan_node_id']):
        raise StateStoreError('Round closure lost its exact pending turn.')
    frozen=saved_full_inputs(view,invocation);units={};attempts=[];last=None;error=None
    for phase in [q['question_id'] for q in round_row['questions']]+['final']:
        variant='default'
        for index in range(4):
            call=staged.saved_call(view,invocation,phase,variant)
            if not call or call['phase'] not in {'received','committed'} or not call['response_ref'] or call['usage'] is None or call['science_updates']:
                raise StateStoreError('Round closure cannot close an unresolved or unaccounted delivery.')
            category,payload,error=staged.classify(view,call,frozen,phase,units)
            attempts.append(dict(phase=phase,variant=variant,call_id=call['call_id'],call_ref=view.reference('model_calls',call['call_id']).as_dict(),
                request_ref=call['request_ref'],response_ref=call['response_ref'],usage=call['usage'],category=category,payload_sha256=None if payload is None else digest(payload)))
            if category=='answer':
                if phase=='final':raise StateStoreError('A valid whole Review must be reused, not closed.')
                units[phase]=payload;break
            following=staged.next_variant(view,invocation,phase,variant,category)
            if following is None or index==3:
                last=call;break
            variant=following
        if last:break
    if preflight:
        if last is None or units or attempts[-1]['variant'] not in {'low','reasoning_low'}:
            raise StateStoreError('Preflight closure requires exhausted low delivery with no valid scientific unit.')
    elif last is None or not any(u['assessment']['status']=='blocking' for u in units.values()):
        raise StateStoreError('Incomplete-round revision requires an earlier valid independent blocking assessment.')
    call_ids={r['call_id'] for r in attempts};actual=set()
    for key,ref in view.references('model_calls'):
        c=view.read_object(ref);req=view.read_object(ObjectRef.parse(c['request_ref']))
        if req['operation_id'].startswith(invocation+':model:'):actual.add(key)
    if actual!=call_ids:raise StateStoreError('Round closure cannot omit an actual call or recovery history.')
    if any(key not in call_ids and c['phase']!='committed' for key,c in active_calls(view)):
        raise StateStoreError('Unrelated unresolved model delivery prevents round closure.')
    network=[]
    for _,ref in view.references('network_operations'):
        item=view.read_object(ref)
        if item['invocation_id'] in call_ids:
            if item['phase']!='received':raise StateStoreError('Round transport must finish before closure.')
            network.append(ref.as_dict())
    if (control.get('diagnostic') or {}).get('error_type')!=attempts[-1]['category']:
        raise StateStoreError('Paused failure differs from the exact exhausted response.')
    return dict(invocation_id=invocation,plan_node_id=prepared['invocation']['plan_node_id'],
        prepared_ref=prepared_ref.as_dict(),snapshot_ref=view.reference('review_input_snapshots',invocation).as_dict(),
        frozen_inputs_sha256=digest(frozen),round_ref=view.reference(cycle.ROUNDS,invocation).as_dict(),
        review_policy_ref=view.reference(cycle.POLICIES,'current').as_dict(),
        turn_id=turn['turn_id'],turn_ref=view.reference('turn_decisions',turn['turn_id']).as_dict(),
        control_ref=view.reference('run_control','current').as_dict(),call_id=last['call_id'],call_ids=sorted(call_ids),
        attempts=attempts,validated_units=units,network_refs=network,
        diagnostic=dict(error_type=attempts[-1]['category'],message=error),
        disposition=DISPOSITION,scientific_verdict=None),frozen


def preflight_proof(view,invocation,frozen):
    from .execution_preflight import execution_preflight,frozen_subject_config,SCHEMA as PREFLIGHT
    from .effective_budget import budget_arguments
    prepared=view.get('skill_invocations',invocation)
    actual=execution_preflight(frozen['experiment'],subject_config=frozen_subject_config(view),
        experiment_commitment=frozen.get('experiment_commitment'),
        **budget_arguments(view,frozen['experiment'],at_state_ref=prepared['invocation']['source_state_ref']))
    saved=frozen.get('execution_preflight')
    if (saved!=actual or actual.get('schema_version')!=PREFLIGHT
            or actual.get('experiment_sha256')!=digest(frozen['experiment'])
            or not any(i.get('blocks') in {'design','collection'} for i in actual.get('issues',[]))):
        raise StateStoreError('Preflight closure requires identical reproducible frozen blockers.')
    return actual


def check_accounted_deliveries(view,attempts,evidence):
    receipt=json.loads(evidence['receipt_utf8'])
    ledger={a['reservation_id']:a for a in receipt['attempts']}
    for attempt in attempts:
        delivery=json.loads(view.read_blob(ObjectRef.parse(attempt['response_ref'])))
        saved=delivery['budget_attempt']
        # Native offline fixtures have no campaign reservation for their synthetic response.
        if saved is None: continue
        billed=ledger.get(saved['reservation_id'])
        if (billed is None or billed['status'] not in {'completed','billing_uncertain'}
                or any(billed[k]!=saved[k] for k in ['base_url','model','input_token_upper_bound',
                    'output_token_limit','reserved_tokens','reserved_cost_microusd'])):
            raise StateStoreError('Review response reservation is missing, unsettled or differs from its receipt.')


def preview(view,invocation,*,preflight=False,_budget=None):
    from .research_revision import preview as revision_preview,pending_requests
    from .research_kernel import native_kernel
    from .plan_state import read_plan
    row,frozen=facts(view,invocation,preflight=preflight)
    if pending_requests(view):raise StateStoreError('Resolve the existing revision before closing another round.')
    instructions=('This independent staged Review is incomplete because its bounded delivery chain exhausted; '
        'no whole-design acceptance or rejection exists. Policy/Proposer must decide whether to revise the current experiment, '
        'obtain evidence, or pursue a substantively different route, preserving the original research goal, all historical objections, '
        'and the authorized money/zero-Subject boundary. Exploratory designs may state justified limitations but require a new independent whole Review. '
        'Resolve or explicitly justify the following valid partial blocking feedback; do not count unreviewed questions as reviewed. '
        'The invalid exhausted answer is diagnostic evidence only, not scientific feedback. '
        'Exact review invocation: '+invocation+'. Frozen inputs SHA256: '+row['frozen_inputs_sha256']+'. '
        'Valid formal assessments with source call and response bindings: '+json.dumps(dict(
            assessments=row['validated_units'],sources=[a for a in row['attempts'] if a['category']=='answer']),ensure_ascii=False,sort_keys=True))
    if preflight:
        from .work_continuation import budget_evidence,check_money
        proof=preflight_proof(view,invocation,frozen)
        evidence=budget_evidence(view) if _budget is None else _budget
        check_accounted_deliveries(view,row['attempts'],evidence)
        row.update(preflight=proof,preflight_sha256=digest(proof),budget_evidence=evidence,
            money=check_money(view,evidence,0))
        instructions=('The independent staged Review exhausted its bounded low delivery without any valid scientific assessment. '
            'There is no scientific acceptance or rejection. Invalid model answers are diagnostic only and are not revision evidence. '
            'The following deterministic execution preflight was recomputed exactly from the original frozen experiment, '
            'subject configuration, commitment and effective budget at the prepared invocation source StateRef. '
            'Original Policy/Proposer must resolve these blockers through substantive scientific revision, evidence or a different route; '
            'do not manufacture analysis defaults, weaken gates, rename unchanged material, or claim unreviewed questions were reviewed. '
            'Preserve all original goals, sources, counterevidence, historical objections, failure costs, money cap and zero Subject. '
            'An exploratory design must state justified inference limitations and obtain a fresh independent whole Review. '
            'Review invocation: '+invocation+'. Frozen inputs SHA256: '+row['frozen_inputs_sha256']+'. '
            'Exact deterministic preflight (not Reviewer feedback): '+json.dumps(proof,ensure_ascii=False,sort_keys=True))
    target=frozen['execution_preflight']['experiment_sha256']
    revision=revision_preview(view,target,instructions)
    producer=view.read_object(ObjectRef.parse(revision['execution_ref']))
    prepared=view.read_object(ObjectRef.parse(producer['prepared_ref']))
    queued={n['node_id'] for n in read_plan(view)['nodes'] if n['state'] in {'pending','ready'}}
    if (prepared['invocation']['capability_id']!='proposal.experiment.design' or queued!={row['plan_node_id']}
            or not queued<=set(revision['impact']['invalidated_nodes']) or not native_kernel(view)._prioritized_revision_enabled()):
        raise StateStoreError('Native revision cannot safely retire this incomplete review.')
    return dict(schema_version=PREFLIGHT_PREVIEW if preflight else PREVIEW,source_state_ref=view.state_ref.as_dict(),**row,revision=revision,
        producer_invocation_id=prepared['invocation']['invocation_id'],requires_matching_revision=True,
        resume_until='design_ready',automatic_dispatch=False)


def validate(row):
    fields={'schema_version','source_state_ref','invocation_id','plan_node_id','prepared_ref','snapshot_ref','frozen_inputs_sha256',
        'round_ref','review_policy_ref','turn_id','turn_ref','control_ref','call_id','call_ids','attempts','validated_units','network_refs',
        'diagnostic','disposition','scientific_verdict','revision','producer_invocation_id','requires_matching_revision','resume_until',
        'automatic_dispatch','reason','created_at'}
    preflight=isinstance(row,dict) and row.get('schema_version')==PREFLIGHT_SCHEMA
    if preflight: fields|={'preflight','preflight_sha256','budget_evidence','money'}
    if (not isinstance(row,dict) or set(row)!=fields or row['schema_version'] not in {SCHEMA,PREFLIGHT_SCHEMA} or row['disposition']!=DISPOSITION
            or row['scientific_verdict'] is not None or row['requires_matching_revision'] is not True
            or row['resume_until']!='design_ready' or row['automatic_dispatch'] is not False
            or not isinstance(row['reason'],str) or not row['reason'].strip()):
        raise StateStoreError('Incomplete review closure fields differ.')
    if preflight and (row['validated_units'] or digest(row['preflight'])!=row['preflight_sha256']):
        raise StateStoreError('Preflight closure cannot claim scientific feedback or change proof.')
    StateRef.parse(row['source_state_ref'])
    for k in ['prepared_ref','snapshot_ref','round_ref','review_policy_ref','turn_ref','control_ref']:ObjectRef.parse(row[k])
    return row


CODEC=ObjectCodec('review_round_closure',SCHEMA,validate)
PREFLIGHT_CODEC=ObjectCodec('review_round_closure',PREFLIGHT_SCHEMA,validate)


def apply(store,report,*,reason,created_at):
    preflight=report.get('schema_version')==PREFLIGHT_PREVIEW
    if report!=preview(store.view(),report['invocation_id'],preflight=preflight):raise StateStoreError('Round closure preview changed.')
    row=validate(dict(report,schema_version=PREFLIGHT_SCHEMA if preflight else SCHEMA,reason=reason,created_at=created_at))
    ref=store.put_object('review_round_closure',row)
    store.commit(StateRef.parse(report['source_state_ref']),CommitBatch((StateUpdate(COLLECTION,row['invocation_id'],ref),),audit_refs=(ref,),reason='exhausted_review_round_closed'))
    return dict(state_ref=store.head().as_dict(),closure_ref=ref.as_dict(),requires_matching_revision=True,automatic_dispatch=False)


def validate_transition(view,batch):
    for u in batch.updates:
        if u.collection==COLLECTION:
            row=validate(view.read_object(u.value))
            preflight=row['schema_version']==PREFLIGHT_SCHEMA
            expected=preview(view,u.key,preflight=preflight,_budget=row.get('budget_evidence'))
            if len(batch.updates)!=1 or batch.terminal or row!=dict(expected,schema_version=row['schema_version'],reason=row['reason'],created_at=row['created_at']):
                raise StateStoreError('Round closure must preserve every exact failure and valid partial source.')
        elif u.collection=='network_operations':
            operation=view.read_object(u.value)
            if any(operation['invocation_id'] in view.read_object(ref)['call_ids'] for _,ref in view.references(COLLECTION)):
                raise StateStoreError('Closed round cannot send another network request.')
