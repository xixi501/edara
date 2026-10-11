"""Bounded preparation model delivery using the original journal and campaign."""
from copy import deepcopy
import json
from .store_v2 import ObjectRef, ObjectCodec, StateRef, StateStoreError, StateUpdate, CommitBatch, digest

SCHEMA='edara.preparation-delivery-budget/v1'
COLLECTION='preparation_delivery_budgets'


class PreparationBudgetUnavailable(StateStoreError):
    """The complete next preparation segment cannot fit its original budget."""


def admit_money(view,evidence,needed):
    from .work_continuation import check_money
    actual=check_money(view,evidence,0)
    if needed>actual['remaining_microusd']:
        raise PreparationBudgetUnavailable(
            f"Complete preparation and protected review require {needed} microusd; "
            f"remaining {actual['remaining_microusd']} microusd.")
    return check_money(view,evidence,needed)


def binding(view, request):
    operation=request['operation_id']
    invocation_id=operation.split(':model:',1)[0]
    prepared=view.get('skill_invocations',invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] not in {'preparation.generate','preparation.review'}:
        return None
    call=prepared['invocation']
    ref=view.reference('research_artifacts',call['inputs']['spec_sha256'])
    if ref is None:raise StateStoreError('Preparation delivery lacks its committed specification.')
    spec=view.read_object(ref)
    requirement=deepcopy({k:v for k,v in spec['requirement'].items() if k not in {'requirement_id','description','resources'}})
    requirement['inputs']=[{k:v for k,v in item.items() if k!='resource_id'} for item in requirement['inputs']]
    requirement['environment'].pop('resource_id',None)
    requirement['environment']['wheels']=[{k:v for k,v in item.items() if k!='resource_id'} for item in requirement['environment']['wheels']]
    # The operation/node/batch name and grants do not replenish a delivery budget.
    result=dict(profile='native-preparation/v1',requirement=requirement,
                phase=call['capability_id'],
                program_sha256=call['inputs']['previous_sha256'] if call['capability_id']=='preparation.review' else None)
    from . import preparation_workspace as workspace
    if workspace.enabled(spec):
        requirement['acceptance']=[{k:v for k,v in rule.items() if k!='rule_id'} for rule in requirement['acceptance']]
        read=lambda sha:view.get('research_artifacts',sha)
        previous=read(call['inputs']['previous_sha256'])
        revision=(workspace.generation_metadata(read,spec,previous)['revision']
                  if call['capability_id']=='preparation.generate' else previous['revision'])
        result.update(profile='native-preparation/v2',code_revision=revision)
        if call['capability_id']=='preparation.review':
            result['program_sha256']=digest(previous['files'])
    return result


def admit(view, request):
    fixed=binding(view,request)
    if fixed is None:return
    operation=request['operation_id'];prior={}
    for _,ref in view.references('model_calls'):
        call=view.read_object(ref);old=view.read_object(ObjectRef.parse(call['request_ref']))
        if binding(view,old)!=fixed:continue
        if old['operation_id']==operation and call['phase'] in {'received','committed'}:return
        if old['operation_id']!=operation:prior[old['operation_id']]=old
    if len(prior)>=2:
        raise StateStoreError('Preparation delivery exhausted: one generation and one targeted repair already used.')
    prepared=view.get('skill_invocations',operation.split(':model:',1)[0])
    selected_repair = (prepared is not None and view.get('repair_requests',prepared['invocation'].get('plan_node_id','')) is not None)
    if prior and ':output:' not in operation and not selected_repair:
        raise StateStoreError('Preparation continuation requires a targeted output repair, not another generation.')
    for old in prior.values():
        if old['parameters']!=request['parameters'] or old['model_identity']!=request['model_identity']:
            raise StateStoreError('Preparation repair cannot change its frozen model parameters or output limit.')


def repair_available(view,request):
    """Do not offer another output repair after the frozen delivery allowance."""
    fixed=binding(view,request)
    if fixed is None:return True
    operations=set()
    for _,ref in view.references('model_calls'):
        call=view.read_object(ref);old=view.read_object(ObjectRef.parse(call['request_ref']))
        if binding(view,old)==fixed:operations.add(old['operation_id'])
    return len(operations)<2


def transport_allowance(view,call,index):
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    fixed=binding(view,request)
    if fixed is None:return None
    if index!=1:return False
    for _,ref in view.references('model_calls'):
        old=view.read_object(ref)
        if old.get('retry') and old['call_id']!=call['call_id']:
            old_request=view.read_object(ObjectRef.parse(old['request_ref']))
            if binding(view,old_request)==fixed:return False
    return True


def facts(view,request):
    fixed=binding(view,request)
    if fixed is None:return None
    from .model_budget_state import read_model_authorization
    from .work_continuation import _config
    from edara.llm.budget import _priced_microusd
    auth=read_model_authorization(view);config=_config(view)
    roles={}
    for name in ('proposer','scientific_reviewer'):
        role=auth['roles'][name]
        parameters=config['roles'][name]['parameters']
        price=next(p for p in config['billing_policy']['pricing']
                   if p['base_url']==role['base_url'] and p['model']==role['identity']['model_id'])
        unit=(_priced_microusd(role['request_input_token_bound'],price['input_microusd_per_million_tokens'])+
              _priced_microusd(parameters['max_tokens'],price['output_microusd_per_million_tokens']))
        versions=3 if fixed['profile']=='native-preparation/v2' else 1
        roles[name]=dict(identity=role['identity'],parameters=parameters,
            input_bound=role['request_input_token_bound'],max_deliveries=2*versions,
            transport_replacements=versions,cost_upper_microusd=3*versions*unit)
    name='proposer' if fixed['phase']=='preparation.generate' else 'scientific_reviewer'
    frozen=roles[name]
    actual=request['parameters']
    # Context admission may reduce output capacity, but cannot change options
    # or increase the ceiling used for the complete segment reservation.
    if (request['model_identity']!=frozen['identity']
            or dict(actual,max_tokens=frozen['parameters']['max_tokens'])!=frozen['parameters']
            or not 0<actual['max_tokens']<=frozen['parameters']['max_tokens']):
        raise StateStoreError('Preparation request differs from its frozen segment model parameters.')
    # Preserve the largest still-declared review reserve; never silently spend it.
    reserve=0
    for _,ref in view.references('turn_decisions'):
        turn=view.read_object(ref)
        commitment=(turn.get('policy_decision') or {}).get('experiment_commitment')
        if commitment:reserve=max(reserve,commitment['analysis_review_reserve_microusd'])
    material=dict(profile=fixed['profile'],requirement=fixed['requirement'])
    return dict(segment_id='preparation-delivery-'+digest(material),binding=material,roles=roles,
                cost_upper_microusd=sum(r['cost_upper_microusd'] for r in roles.values()),
                protected_review_reserve_microusd=reserve)


def ensure_paid_segment(store,request_ref):
    request=store.read_object(request_ref);view=store.view();current=facts(view,request)
    if current is None:return
    existing=view.get(COLLECTION,current['segment_id'])
    if existing is not None:
        if any(existing[k]!=v for k,v in current.items() if k!='protected_review_reserve_microusd'):
            raise StateStoreError('Preparation delivery cannot change its frozen segment parameters.')
        from .work_continuation import budget_evidence, check_money
        admit_money(view,budget_evidence(view),remaining_upper(view,existing,request)+max(existing['protected_review_reserve_microusd'],current['protected_review_reserve_microusd']))
        return
    from .work_continuation import budget_evidence,check_money
    from .contracts import canonical_json_bytes
    from .task_state import CAPSULE_SCHEMA
    evidence=budget_evidence(view)
    money=admit_money(view,evidence,current['cost_upper_microusd']+current['protected_review_reserve_microusd'])
    eref=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(evidence))
    row=dict(schema_version=SCHEMA,source_state_ref=view.state_ref.as_dict(),request_ref=request_ref.as_dict(),
             budget_evidence_ref=eref.as_dict(),money=money,**current)
    ref=store.put_object('research_artifact',row)
    store.commit(view.state_ref,CommitBatch((StateUpdate(COLLECTION,row['segment_id'],ref),),
                                           audit_refs=(ref,eref),reason='preparation_delivery_budget_frozen'))


def validate(row):
    from .resources import exact
    exact(row,{'schema_version','source_state_ref','request_ref','budget_evidence_ref','money',
               'segment_id','binding','roles','cost_upper_microusd','protected_review_reserve_microusd'},'Preparation delivery budget')
    if row['schema_version']!=SCHEMA or row['segment_id']!='preparation-delivery-'+digest(row['binding']):
        raise StateStoreError('Preparation segment identity changed.')
    StateRef.parse(row['source_state_ref']);ObjectRef.parse(row['request_ref']);ObjectRef.parse(row['budget_evidence_ref'])
    return row


def validate_transition(view,batch):
    from .work_continuation import check_money
    for u in batch.updates:
        if u.collection!=COLLECTION:continue
        row=validate(view.read_object(u.value));fixed=facts(view,view.read_object(ObjectRef.parse(row['request_ref'])))
        evidence=json.loads(view.read_blob(ObjectRef.parse(row['budget_evidence_ref'])))
        if (fixed is None or any(row[k]!=v for k,v in fixed.items()) or view.reference(COLLECTION,u.key) is not None
                or row['source_state_ref']!=view.state_ref.as_dict() or u.key!=row['segment_id']
                or row['money']!=check_money(view,evidence,row['cost_upper_microusd']+row['protected_review_reserve_microusd'])):
            raise StateStoreError('Preparation funding is not bound to its complete original segment.')


CODEC=ObjectCodec('research_artifact',SCHEMA,validate,'artifact_json')


def remaining_upper(view,segment,request):
    # Count only sent or received attempts, retaining every recovery index.
    # Prepared reservations remain conservatively included in the next bound.
    sent={'preparation.generate':0,'preparation.review':0}
    for _,ref in view.references('model_calls'):
        call=view.read_object(ref)
        previous=view.read_object(ObjectRef.parse(call['request_ref']))
        fixed=binding(view,previous)
        if fixed is None or fixed['requirement']!=segment['binding']['requirement'] or fixed['profile']!=segment['binding']['profile']:continue
        if call['phase'] not in {'dispatched','received','committed'}:continue
        # Replacement calls have distinct durable rows; count each row once.
        sent[fixed['phase']]+=1
    return sum(max(0,(r:=segment['roles'][role])['max_deliveries']+r['transport_replacements']-sent[cap])
               *r['cost_upper_microusd']//(r['max_deliveries']+r['transport_replacements'])
               for cap,role in [('preparation.generate','proposer'),('preparation.review','scientific_reviewer')])
