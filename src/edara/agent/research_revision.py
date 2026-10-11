"""Human revision requests consumed by the existing Policy and execution loop."""
from __future__ import annotations

import json

from .store_v2 import CommitBatch, ObjectCodec, ObjectRef, StateRef, StateStoreError, StateUpdate, digest
from .execution_state import read_skill_execution

SCHEMA = 'edara.research-revision-request/v1'
AUTONOMOUS_SCHEMA = 'edara.research-revision-request/v2'
NESTED_SCHEMA = 'edara.research-revision-request/v3'
PREPARATION_SCHEMA = 'edara.research-revision-request/v4'
OPERATOR_PREPARATION_SCHEMA = 'edara.research-revision-request/v5'
SCIENTIFIC_SCHEMA = 'edara.research-revision-request/v6'
MIXED_SCIENTIFIC_SCHEMA = 'edara.research-revision-request/v7'
SOURCE_SCIENTIFIC_SCHEMA = 'edara.research-revision-request/v8'
SCIENTIFIC_SCHEMAS = {SCIENTIFIC_SCHEMA, MIXED_SCIENTIFIC_SCHEMA, SOURCE_SCIENTIFIC_SCHEMA}
PREPARATION_SCHEMAS = {PREPARATION_SCHEMA, OPERATOR_PREPARATION_SCHEMA}
AUTONOMOUS_SCHEMAS = {AUTONOMOUS_SCHEMA, NESTED_SCHEMA}
LINKED_CONSUMER_SCHEMA = 'edara.linked-revision-consumer/v1'
REVIEW_CONSUMER_SCHEMA = 'edara.proposal-review-consumer/v1'
REVIEW_OUTCOME_SCHEMA = 'edara.research-revision-outcome/v2'
SUPPLEMENT_RETURN_SCHEMA = 'edara.revision-supplement-return/v1'
SUPPLEMENT_OUTCOME_SCHEMA = 'edara.research-revision-outcome/v3'
LINKED_STRATEGIES = {'narrow': 0, 'method': 1, 'experiment': 2}
SELECTION_SCHEMA = 'edara.research-revision-selection/v2'
OUTCOME_SCHEMA = 'edara.research-revision-outcome/v1'


def validate_request(value):
    fields = {'schema_version', 'request_id', 'source_state_ref', 'target_ref',
              'execution_ref', 'instructions', 'created_at'}
    if isinstance(value,dict) and value.get('schema_version') in SCIENTIFIC_SCHEMAS:
        fields.update({'origin','parent_ref'})
        origin=value.get('origin')
        if not isinstance(origin,dict) or set(origin)!={'kind','record_ref','sources'} or origin['kind']!='scientific_feasibility':
            raise StateStoreError('Scientific revision requires its native source findings.')
        ObjectRef.parse(origin['record_ref'])
        for ref in origin['sources'].values():ObjectRef.parse(ref)
        if value.get('parent_ref') is not None:ObjectRef.parse(value['parent_ref'])
    autonomous = isinstance(value, dict) and value.get('schema_version') in AUTONOMOUS_SCHEMAS
    if isinstance(value, dict) and value.get('schema_version') == PREPARATION_SCHEMA:
        fields.update({'origin', 'parent_ref'})
        origin = value.get('origin')
        expected={'kind','activation_ref'}
        if isinstance(origin,dict) and origin.get('kind')=='preparation_validation':
            expected.add('failure_execution_ref')
            if ObjectRef.parse(origin.get('failure_execution_ref')).kind!='skill_execution':
                raise StateStoreError('Preparation failure requires its native execution.')
        if isinstance(origin,dict) and origin.get('kind')=='preparation_resource':
            expected.add('request_refs')
            if not isinstance(origin.get('request_refs'),list) or not origin['request_refs']:
                raise StateStoreError('Preparation resource revision requires actual unresolved requests.')
            for ref in origin['request_refs']:ObjectRef.parse(ref)
        if not isinstance(origin, dict) or set(origin) != expected or origin['kind'] not in {'preparation_contract','preparation_validation','preparation_resource'}:
            raise StateStoreError('Preparation revision lacks its structural source.')
        ObjectRef.parse(origin['activation_ref'])
        if value.get('parent_ref') is not None: ObjectRef.parse(value['parent_ref'])
        if 'consumer' in value:
            fields.add('consumer')
            from .preparation_revision import validate_consumer as validate_preparation_consumer
            validate_preparation_consumer(value['consumer'])
    if isinstance(value, dict) and value.get('schema_version') == OPERATOR_PREPARATION_SCHEMA:
        fields.update({'origin', 'parent_ref'})
        origin = value.get('origin')
        if (not isinstance(origin, dict) or set(origin) != {'kind', 'review_execution_ref'}
                or origin['kind'] != 'operator_preparation_diagnostic'
                or ObjectRef.parse(origin['review_execution_ref']).kind != 'skill_execution'):
            raise StateStoreError('Operator preparation diagnosis requires its actual Review source.')
        parent = ObjectRef.parse(value['parent_ref'])
        if parent.kind != 'revision_request' or parent.object_schema != SCHEMA:
            raise StateStoreError('Operator preparation diagnosis requires its explicit parent.')
        if 'consumer' in value:
            fields.add('consumer')
            from .preparation_revision import validate_consumer as validate_preparation_consumer
            validate_preparation_consumer(value['consumer'])
    if autonomous:
        fields.add('origin')
        if value['schema_version'] == NESTED_SCHEMA:
            fields.add('parent_ref')
            parent = ObjectRef.parse(value['parent_ref'])
            if parent.kind != 'revision_request' or parent.object_schema != SCHEMA:
                raise StateStoreError('Nested revision requires its explicit parent request.')
        if 'consumer' in value:
            fields.add('consumer')
            validate_consumer(value['consumer'])
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] not in {SCHEMA, *SCIENTIFIC_SCHEMAS, *PREPARATION_SCHEMAS, *AUTONOMOUS_SCHEMAS}:
        raise StateStoreError('Revision request fields differ.')
    if autonomous:
        origin = value['origin']
        if (not isinstance(origin, dict) or set(origin) != {'kind','feedback_ref','draft_ref','source_call_id','source_kind'}
                or origin['kind'] != 'proposal_generation'
                or origin['source_kind'] not in {'model_refusal','part_diagnostic','assembly_diagnostic'}):
            raise StateStoreError('Autonomous revision needs its actual Proposal source.')
        ObjectRef.parse(origin['feedback_ref']); ObjectRef.parse(origin['draft_ref'])
        if not isinstance(origin['source_call_id'], str) or not origin['source_call_id']:
            raise StateStoreError('Autonomous revision lacks its actual source call.')
    StateRef.parse(value['source_state_ref'])
    ObjectRef.parse(value['target_ref'])
    if ObjectRef.parse(value['execution_ref']).kind != 'skill_execution':
        raise StateStoreError('Revision requires its producing execution.')
    from .contracts import _created_at
    _created_at(value['created_at'], 'Revision time')
    if not isinstance(value['instructions'], str) or not value['instructions'].strip():
        raise StateStoreError('Revision instructions are required.')
    if value['request_id'] != 'revision-' + digest({k:v for k,v in value.items() if k != 'request_id'}):
        raise StateStoreError('Revision identity differs.')
    return value


def validate_consumer(value):
    if isinstance(value,dict) and value.get('schema_version')==REVIEW_CONSUMER_SCHEMA:
        fields={'schema_version','source_prepared_ref','producer_execution_ref','result_review_execution_ref',
            'execution_card_ref','source_escalation_ref','dependencies','inputs','artifact_refs'}
        if set(value)!=fields:
            raise StateStoreError('Expansion review consumer fields differ.')
        for key in ('source_prepared_ref','producer_execution_ref','result_review_execution_ref',
                'execution_card_ref','source_escalation_ref'):
            ObjectRef.parse(value[key])
        if (not isinstance(value['dependencies'],list) or len(value['dependencies'])!=1
                or not isinstance(value['inputs'],dict) or set(value['inputs'])!={
                    'candidate_sha256','method_sha256','experiment_plan_sha256','evidence_view_sha256','research_review_sha256'}
                or not isinstance(value['artifact_refs'],dict) or set(value['artifact_refs'])!={
                    'candidate_sha256','method_sha256','experiment_plan_sha256'}):
            raise StateStoreError('Expansion review requires the complete actual previous experiment and result.')
        for key,ref in value['artifact_refs'].items():
            if ObjectRef.parse(ref).sha256!=value['inputs'][key]:
                raise StateStoreError('Expansion review artifact binding differs.')
        return value
    return validate_linked_consumer(value)


def validate_linked_consumer(value):
    fields = {'schema_version','source_prepared_ref','review_execution_ref','producer_execution_ref',
              'dependencies','inputs','artifact_refs'}
    if not isinstance(value,dict) or set(value)!=fields or value['schema_version']!=LINKED_CONSUMER_SCHEMA:
        raise StateStoreError('Linked revision consumer fields differ.')
    for key in ('source_prepared_ref','review_execution_ref','producer_execution_ref'):
        ObjectRef.parse(value[key])
    if (not isinstance(value['dependencies'],list) or len(value['dependencies'])!=1
            or not isinstance(value['dependencies'][0],str)
            or not isinstance(value['inputs'],dict) or set(value['inputs']) != {
                'candidate_sha256','method_sha256','experiment_plan_sha256','evidence_view_sha256','ledger_sha256','strategy_code'}
            or not isinstance(value['artifact_refs'],dict) or set(value['artifact_refs'])!={
                'candidate_sha256','method_sha256','experiment_plan_sha256'}):
        raise StateStoreError('Linked revision requires its complete current reviewed scientific inputs.')
    for key, ref in value['artifact_refs'].items():
        if ObjectRef.parse(ref).sha256!=value['inputs'][key]:
            raise StateStoreError('Linked revision artifact identity differs from its input.')
    return value


def _current_linked_producer(view, inputs):
    """Current experiment proof is separate from the origin of its method."""
    from .research_history import execution_provenance
    outputs={'candidate_sha256':'revised_candidate_sha256','method_sha256':'revised_method_sha256',
        'experiment_plan_sha256':'revised_experiment_sha256'}
    candidates=[row for row in execution_provenance(view)
        if row['capability_id']=='proposal.design.revise' and row['execution_status']=='completed'
        and all(row['output_bindings'].get(outputs[key])==inputs[key]
            for key in ('candidate_sha256','method_sha256'))]
    exact=[row for row in candidates if row['output_bindings'].get('revised_experiment_sha256')==inputs['experiment_plan_sha256']]
    introduced=[row for row in candidates if inputs['method_sha256'] not in row['input_versions'].get('method_sha256',[])]
    producers=exact or introduced
    if len(producers)>1:
        raise StateStoreError('Current linked scientific materials have ambiguous producing executions.')
    return producers[0] if producers else None


def _linked_consumer(view, invocation):
    """Resolve the current linked product, never its producer's earlier inputs."""
    from .research_history import execution_provenance
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    if invocation['capability_id']!='proposal.design.revise':
        return None
    inputs=invocation['inputs']
    outputs={'candidate_sha256':'revised_candidate_sha256','method_sha256':'revised_method_sha256',
             'experiment_plan_sha256':'revised_experiment_sha256'}
    producer=_current_linked_producer(view,inputs)
    if producer is None:
        return None
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    dependencies=nodes[invocation['plan_node_id']]['dependencies']
    reviews=[execution for execution in read_skill_executions(view)
        if execution['skill_invocation']['plan_node_id'] in dependencies
        and execution['skill_invocation']['capability_id']=='proposal.design.review'
        and execution['skill_result']['status']=='completed'
        and execution['skill_result']['outputs']['ledger_sha256']==inputs['ledger_sha256']
        and all(execution['skill_invocation']['inputs'][key]==inputs[key]
                for key in (*outputs,'evidence_view_sha256'))]
    if len(reviews)!=1 or dependencies!=[reviews[0]['skill_invocation']['plan_node_id']]:
        raise StateStoreError('Linked revision lacks its exact current independent Review and ledger.')
    if nodes[dependencies[0]]['state']!='verified':
        raise StateStoreError('Linked revision Review is no longer current.')
    refs={key:view.reference('research_artifacts',inputs[key]) for key in outputs}
    if any(ref is None for ref in refs.values()):
        raise StateStoreError('Linked revision current scientific artifacts are unavailable.')
    body=dict(schema_version=LINKED_CONSUMER_SCHEMA,
        source_prepared_ref=view.reference('skill_invocations',invocation['invocation_id']).as_dict(),
        review_execution_ref=view.reference('executions',reviews[0]['skill_invocation']['invocation_id']).as_dict(),
        producer_execution_ref=producer['execution_ref'], dependencies=list(dependencies),inputs=dict(inputs),
        artifact_refs={key:ref.as_dict() for key,ref in refs.items()})
    return producer,validate_linked_consumer(body)


def _review_consumer(view, invocation, escalation_ref):
    """An expansion has no new experiment or issue ledger: request real review."""
    from .research_history import execution_provenance
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    if invocation['capability_id']!='proposal.experiment.design':
        return None
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    dependencies=nodes[invocation['plan_node_id']]['dependencies']
    reviews=[e for e in read_skill_executions(view)
        if e['skill_invocation']['plan_node_id'] in dependencies
        and e['skill_invocation']['capability_id']=='analysis.result.review'
        and e['skill_result']['status']=='completed']
    if not reviews:
        return None
    if len(reviews)!=1 or dependencies!=[reviews[0]['skill_invocation']['plan_node_id']] or nodes[dependencies[0]]['state']!='verified':
        raise StateStoreError('Expansion scientific review has ambiguous result ancestry.')
    review=reviews[0]
    result_sha=review['skill_result']['outputs']['result_review_sha256']
    result=view.get('research_artifacts',result_sha)
    card_ref=view.reference('research_artifacts',result['execution_card_sha256'])
    card=view.read_object(card_ref)
    if (result['scientifically_valid'] is not True or any(card[key]!=invocation['inputs'][key]
            for key in ('candidate_sha256','method_sha256','evidence_view_sha256'))):
        raise StateStoreError('Expansion refusal differs from the actual scientifically reviewed experiment.')
    outputs={'candidate_sha256':'revised_candidate_sha256','method_sha256':'revised_method_sha256',
        'experiment_plan_sha256':'revised_experiment_sha256'}
    producer=_current_linked_producer(view,card)
    if producer is None:
        return None
    inputs={key:card[key] for key in (*outputs,'evidence_view_sha256')}
    inputs['research_review_sha256']=result_sha
    refs={key:view.reference('research_artifacts',inputs[key]) for key in outputs}
    if any(ref is None for ref in refs.values()):
        raise StateStoreError('Expansion review lacks the complete previous scientific materials.')
    consumer=dict(schema_version=REVIEW_CONSUMER_SCHEMA,
        source_prepared_ref=view.reference('skill_invocations',invocation['invocation_id']).as_dict(),
        producer_execution_ref=producer['execution_ref'],
        result_review_execution_ref=view.reference('executions',review['skill_invocation']['invocation_id']).as_dict(),
        execution_card_ref=card_ref.as_dict(),source_escalation_ref=escalation_ref.as_dict(),
        dependencies=dependencies,inputs=inputs,artifact_refs={key:ref.as_dict() for key,ref in refs.items()})
    return producer,validate_consumer(consumer)


def review_consumer_request(view, node_id):
    selection=view.get('revision_selections',node_id)
    if selection is None or selection['purpose']!='revise':
        return None
    request=view.get('revision_requests',selection['request_id'])
    if request is None or request.get('consumer',{}).get('schema_version')!=REVIEW_CONSUMER_SCHEMA:
        return None
    if node_id!='node-'+request['request_id']+'-review':
        raise StateStoreError('Expansion review consumer node differs from its explicit Policy selection.')
    return request


def review_scientific_feedback(view, inputs):
    """Bind both direct review and post-evidence review to the real refusal."""
    from .turn_state import pending_turn
    turn=pending_turn(view)
    if turn is None or turn['selected_action'].get('capability_id')!='proposal.design.review':
        return None
    node_id=turn['selected_action']['plan_node_id']
    request=review_consumer_request(view,node_id)
    if request is not None:
        if request['consumer']['inputs']!=inputs:
            raise StateStoreError('Independent expansion review changed its current complete materials.')
    else:
        request=node_request(view,node_id)
        if (request is None or 'consumer' not in request
                or _supplement_selection(view,request,node_id) is None):
            return None
        returned=view.get('revision_supplement_returns',request['request_id'])
        if returned is None or returned['status']!='coverage_reviewed':
            raise StateStoreError('Post-evidence scientific review lacks its actual reviewed evidence return.')
    if view.reference('revision_outcomes',request['request_id']) is not None:
        return None
    from .proposal_scientific_source import scientific_revision_source
    feedback=dict(source=scientific_revision_source(view,request),original_purpose=request['instructions'])
    returned=view.get('revision_supplement_returns',request['request_id'])
    if returned is not None:
        feedback['supplement_return']=returned
    consumer=request['consumer']
    if (consumer['schema_version']==REVIEW_CONSUMER_SCHEMA and inputs['research_review_sha256']=='0'*64):
        result_sha=consumer['inputs']['research_review_sha256']
        result=view.get('research_artifacts',result_sha)
        old_inputs=consumer['inputs']
        source=view.read_object(ObjectRef.parse(consumer['source_prepared_ref']))['invocation']
        from .research_cycle import review_followup_intent
        feedback['prior_reviewed_design']=dict(
            candidate=view.get('research_artifacts',old_inputs['candidate_sha256']),
            method=view.get('research_artifacts',old_inputs['method_sha256']),
            experiment=view.get('research_artifacts',old_inputs['experiment_plan_sha256']),
            execution_card_ref=consumer['execution_card_ref'],bindings=dict(old_inputs),
            result_review=result,analysis=view.get('research_artifacts',result['primary_execution_sha256']),
            followup_intent=review_followup_intent(view,result_sha,
                before_sequence=source['source_state_ref']['sequence']))
    if request['consumer']['inputs']['experiment_plan_sha256']==inputs['experiment_plan_sha256']:
        feedback['unresolved_operation']='The expanded experiment was not produced. Reviewing the existing experiment does not complete expansion or authorize new collection.'
    else:
        feedback['unresolved_operation']='A new complete candidate design was produced after supplementation. Evaluate it with the original scientific refusal and remaining evidence gaps; evidence return alone is not scientific acceptance.'
    return feedback


def consumer_inputs(view, request, node):
    """Bind Policy's chosen existing strategy to the exact refusal-time materials."""
    if request.get('consumer',{}).get('schema_version')=='edara.preparation-author-consumer/v1':
        from .preparation_revision import consumer_inputs as preparation_inputs
        return preparation_inputs(view,request,node)
    original=read_skill_execution(view,ObjectRef.parse(request['execution_ref']))['skill_invocation']
    if 'consumer' not in request:
        return dict(original['inputs'])
    consumer=validate_consumer(request['consumer'])
    source=view.read_object(ObjectRef.parse(consumer['source_prepared_ref']))['invocation']
    if consumer['schema_version']==REVIEW_CONSUMER_SCHEMA:
        binding=_review_consumer(view,source,ObjectRef.parse(request['origin']['draft_ref']))
        if (binding is None or binding[1]!=consumer or consumer['producer_execution_ref']!=request['execution_ref']
                or node['capability_id']!='proposal.design.review' or node['dependencies']!=consumer['dependencies']
                or review_consumer_request(view,node['node_id'])!=request):
            raise StateStoreError('Expansion review consumer differs from its real sources and Policy selection.')
        return dict(consumer['inputs'])
    binding=_linked_consumer(view,source)
    if (binding is None or binding[1]!=consumer
            or consumer['producer_execution_ref']!=request['execution_ref']
            or original['capability_id']!='proposal.design.revise'
            or node['capability_id']!=original['capability_id']
            or node['dependencies']!=consumer['dependencies']):
        raise StateStoreError('Linked revision consumer differs from its bound current scientific source.')
    strategies={'node-'+request['request_id']+'-'+name:code for name,code in LINKED_STRATEGIES.items()}
    if node['node_id'] not in strategies:
        raise StateStoreError('Linked revision requires a Policy-selected supported strategy.')
    selection=view.get('revision_selections',node['node_id'])
    if (selection is None or selection['request_id']!=request['request_id'] or selection['purpose']!='revise'):
        raise StateStoreError('Linked revision strategy lacks its actual Policy selection.')
    return dict(consumer['inputs'],strategy_code=strategies[node['node_id']])


def parse_revision_material(value):
    identity=value.removeprefix('revision:')
    request_id,separator,strategy=identity.partition(':')
    if separator and strategy not in {*LINKED_STRATEGIES,'review'}:
        raise StateStoreError('Revision material has an unsupported explicit consumer strategy.')
    return request_id,strategy if separator else None


def bind_revision_material(value, capability, dependencies):
    request_id,strategy=parse_revision_material(value)
    if strategy is not None:
        expected='proposal.design.review' if strategy=='review' else 'proposal.design.revise'
        if capability!=expected:
            raise StateStoreError('Revision material strategy has another scientific consumer.')
    return dict(node_id='node-'+request_id+('' if strategy is None else '-'+strategy),
        capability_id=capability,dependencies=dependencies,state='pending')


def validate_selection(value):
    from .discovery_planning import validate_discovery_request, REQUEST_SCHEMA
    if set(value) != {'schema_version', 'request_id', 'purpose', 'turn_ref', 'source_state_ref', 'research_intent'} or value['schema_version'] != SELECTION_SCHEMA:
        raise StateStoreError('Revision selection fields differ.')
    if value['purpose'] not in {'revise', 'supplement'}:
        raise StateStoreError('Revision selection purpose differs.')
    validate_discovery_request({k:v for k,v in value.items() if k not in {'request_id', 'purpose'}} | {'schema_version': REQUEST_SCHEMA})
    return value


def validate_supplement_return(value):
    fields={'schema_version','request_id','request_ref','selection_ref','source_state_ref',
        'execution_ref','prepared_ref','model_call_refs','status','reason_code','coverage_ref',
        'evidence_refs','added_relation_pairs','remaining_gaps'}
    if (not isinstance(value,dict) or set(value)!=fields or value['schema_version']!=SUPPLEMENT_RETURN_SCHEMA
            or value['status'] not in {'coverage_reviewed','no_material','failed'}):
        raise StateStoreError('Scientific supplementation return fields differ.')
    StateRef.parse(value['source_state_ref'])
    for key in ('request_ref','selection_ref','execution_ref','prepared_ref'):
        ObjectRef.parse(value[key])
    if value['coverage_ref'] is not None:
        ObjectRef.parse(value['coverage_ref'])
    if (value['status']=='coverage_reviewed')!=(value['coverage_ref'] is not None):
        raise StateStoreError('Evidence sufficiency cannot be invented without the actual coverage execution.')
    for key in ('model_call_refs','evidence_refs'):
        if not isinstance(value[key],list):
            raise StateStoreError('Evidence return sources must be explicit lists.')
        for ref in value[key]: ObjectRef.parse(ref)
    if (not isinstance(value['added_relation_pairs'],list) or any(not isinstance(row,list) or len(row)!=2
            or not all(isinstance(v,str) and v for v in row) for row in value['added_relation_pairs'])
            or not isinstance(value['remaining_gaps'],list) or not value['reason_code']):
        raise StateStoreError('Evidence return needs explicit additions, unresolved gaps and stop reason.')
    return value


def validate_outcome(value):
    fields={'schema_version', 'request_id', 'execution_ref', 'replacements', 'impact'}
    if value.get('schema_version')==REVIEW_OUTCOME_SCHEMA:
        fields|={'disposition','remaining_work'}
        if (value.get('disposition')!='independent_review_requires_revision' or value.get('replacements')!={}
                or value.get('remaining_work')!=['No expanded experiment was produced; use the real review ledger for scientific revision.']):
            raise StateStoreError('Review handoff cannot claim a completed expansion.')
    if value.get('schema_version')==SUPPLEMENT_OUTCOME_SCHEMA:
        fields|={'disposition','return_ref','reviewed_inputs','new_experiment','accepted'}
        if (value.get('disposition')!='supplement_return_reviewed' or value.get('replacements')!={}
                or not isinstance(value.get('new_experiment'),bool) or not isinstance(value.get('accepted'),bool)
                or not isinstance(value.get('reviewed_inputs'),dict)):
            raise StateStoreError('Supplement handoff requires the actual independent complete design Review.')
        ObjectRef.parse(value['return_ref'])
    if set(value) != fields or value['schema_version'] not in {OUTCOME_SCHEMA,REVIEW_OUTCOME_SCHEMA,SUPPLEMENT_OUTCOME_SCHEMA}:
        raise StateStoreError('Revision outcome fields differ.')
    ObjectRef.parse(value['execution_ref'])
    return value


CODECS = (ObjectCodec('revision_request', SCHEMA, validate_request),
          ObjectCodec('revision_request', AUTONOMOUS_SCHEMA, validate_request),
          ObjectCodec('revision_request', NESTED_SCHEMA, validate_request),
          ObjectCodec('revision_request', PREPARATION_SCHEMA, validate_request),
          ObjectCodec('revision_request', OPERATOR_PREPARATION_SCHEMA, validate_request),
          ObjectCodec('revision_request', SCIENTIFIC_SCHEMA, validate_request),
          ObjectCodec('revision_request', MIXED_SCIENTIFIC_SCHEMA, validate_request),
          ObjectCodec('revision_request', SOURCE_SCIENTIFIC_SCHEMA, validate_request),
          ObjectCodec('revision_outcome', OUTCOME_SCHEMA, validate_outcome),
          ObjectCodec('revision_outcome', REVIEW_OUTCOME_SCHEMA, validate_outcome),
          ObjectCodec('revision_outcome', SUPPLEMENT_OUTCOME_SCHEMA, validate_outcome),
          ObjectCodec('revision_supplement_return', SUPPLEMENT_RETURN_SCHEMA, validate_supplement_return))


def pending_requests(view):
    return [view.read_object(ref) for key, ref in view.references('revision_requests')
            if view.reference('revision_outcomes', key) is None]


def active_requests(view):
    """An upstream child suspends, but never completes, its parent obligation."""
    pending = pending_requests(view)
    suspended = {r['parent_ref']['sha256'] for r in pending if r.get('parent_ref') is not None}
    return [r for r in pending if view.reference('revision_requests', r['request_id']).sha256 not in suspended]


def _escalation_parent(view, feedback):
    pending = pending_requests(view)
    if not pending:
        return None
    invocation = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
    owner = invocation_request(view, invocation['invocation_id'])
    if (len(pending) != 1 or owner != pending[0] or owner['schema_version'] != SCHEMA
            or invocation['capability_id'] != 'proposal.experiment.design'
            or read_skill_execution(view, ObjectRef.parse(owner['execution_ref']))['skill_invocation']['capability_id'] != 'proposal.experiment.design'):
        raise StateStoreError('Scientific escalation does not own the sole unresolved experiment revision.')
    return owner


def prioritized_request(context, plan):
    """Hold only unexecuted descendants of one valid explicit revision."""
    from .execution_state import read_skill_executions
    from .turn_state import pending_turn
    view = context.store.view
    requests = pending_requests(view)
    explicit = [r for r in requests if r['schema_version'] == SCHEMA]
    if len(explicit) != 1 or pending_turn(view) is not None:
        return None
    request = explicit[0]
    parent_ref = view.reference('revision_requests', request['request_id']).as_dict()
    if any(r != request and r.get('parent_ref') != parent_ref for r in requests):
        return None
    original = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
    try:
        report = preview(view, request['target_ref']['sha256'], request['instructions'],
                         execution_id=original['invocation_id'])
    except StateStoreError:
        return None
    nodes = {n['node_id']:n for n in plan['nodes']}
    queued = {k for k,n in nodes.items() if n['state'] in {'pending', 'ready'}}
    if not queued:
        return None
    executed = {e['skill_invocation']['plan_node_id'] for e in read_skill_executions(view)}
    held = queued & set(report['impact']['invalidated_nodes']) - executed
    repairs = set()
    for key in queued - held:
        repair = view.get('repair_requests', key)
        if repair is None:
            owner = node_request(view, key)
        else:
            owner = feedback_request(view, repair['feedback_id'])
        if owner is None or (owner['request_id'] != request['request_id'] and owner.get('parent_ref') != parent_ref):
            return None
        if repair is not None:
            repairs.add(key)
    if not held:
        return None
    return dict(request=request, held_nodes=sorted(held), repair_nodes=sorted(repairs))


def feedback_request(view, feedback_id):
    feedback = view.get('output_feedback', feedback_id)
    if feedback is None or feedback['prepared_ref'] is None:
        return None
    call = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
    return invocation_request(view, call['invocation_id'])


def preview(view, target, instructions, *, execution_id=None):
    from .research_history import execution_provenance
    from .execution_state import read_skill_executions
    from .research_impact import revision_impact
    from .research_capability_routing import RESEARCH_PRIMARY_OUTPUT
    from .proposal_capability_routing import PROPOSAL_PRIMARY_OUTPUT
    if not isinstance(instructions, str) or not instructions.strip():
        raise StateStoreError('Revision instructions are required.')
    ref = view.reference('research_artifacts', target)
    if ref is None:
        raise StateStoreError('Revision target is not a committed research artifact.')
    primary = {**RESEARCH_PRIMARY_OUTPUT, **PROPOSAL_PRIMARY_OUTPUT}
    candidates = [row for row in execution_provenance(view)
        if row['applicability'] == 'verified' and row['execution_status'] == 'completed'
        and row['output_bindings'].get(primary.get(row['capability_id'])) == target
        and target not in {sha for values in row['input_versions'].values() for sha in values}
        and (execution_id is None or row['invocation_id'] == execution_id)]
    if len(candidates) != 1:
        raise StateStoreError('Revision requires one active producing execution; select --execution when ambiguous.')
    producer = candidates[0]
    execution = read_skill_execution(view, ObjectRef.parse(producer['execution_ref']))
    if 'model_calls' not in execution['skill_spec']['required_permissions']:
        raise StateStoreError('Immutable sources and deterministic outputs require revising their upstream input.')
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    if any(nodes[key]['state'] != 'verified' for key in nodes[producer['plan_node_id']]['dependencies']):
        raise StateStoreError('Target inputs are no longer current; revise the active upstream artifact.')
    return dict(schema_version='edara.research-revision-preview/v1',
        state_ref=view.state_ref.as_dict(), target_ref=ref.as_dict(),
        execution_ref=producer['execution_ref'], instructions=instructions.strip(),
        impact=revision_impact(read_skill_executions(view), nodes, [target],
            replaced_nodes=[producer['plan_node_id']], producer_nodes=[producer['plan_node_id']], view=view),
        scientific_judgment=['Whether new evidence is needed', 'Whether the revised design passes review'])


def apply(store, *, expected, target, instructions, created_at, execution_id=None):
    from .run_control import control_batch
    if store.head() != expected:
        raise StateStoreError('Revision StateRef changed; preview the current state again.')
    report = preview(store.view(), target, instructions, execution_id=execution_id)
    body = dict(schema_version=SCHEMA, source_state_ref=expected.as_dict(),
        target_ref=report['target_ref'], execution_ref=report['execution_ref'],
        instructions=report['instructions'], created_at=created_at)
    request = validate_request(body | {'request_id':'revision-' + digest(body)})
    batch = control_batch(store, status='paused', reason_code='revision_requested', created_at=created_at)
    ref = store.put_object('revision_request', request)
    store.commit(expected, CommitBatch((*batch.updates,
        StateUpdate('revision_requests', request['request_id'], ref)), reason='revision_requested'))
    return dict(request=request, state_ref=store.head().as_dict(), impact=report['impact'])


def autonomous_request(view, feedback_ref, draft_ref, *, created_at):
    """Bind a generation refusal to the existing upstream method revision path."""
    feedback = view.read_object(feedback_ref)
    from .proposal_escalation import validate as validate_escalation, COLLECTION
    source = validate_escalation(view.read_object(draft_ref))
    diagnostic = feedback['errors'].get('proposal_scientific_revision_required')
    source_diagnostic = '; '.join(row['message'] for row in source['diagnostics'])
    if source['source_kind'] in {'model_refusal','part_diagnostic'}:
        part=view.read_object(ObjectRef.parse(source['source_part_ref']))
        source_call_id=part['call_id']
    else:
        source_call_id=source['composition']['attempts'][-1]['call_id']
    if (not diagnostic or diagnostic != source_diagnostic
            or view.reference(COLLECTION,draft_ref.sha256)!=draft_ref
            or source_call_id != feedback['candidate_source_call_id']):
        raise StateStoreError('Autonomous revision is not supported by a saved scientific refusal or assembly diagnosis.')
    invocation = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
    if invocation['capability_id'] not in {'proposal.experiment.design','proposal.design.revise'}:
        raise StateStoreError('Autonomous revision has another source capability.')
    failed = view.get('executions', invocation['invocation_id'])
    if (failed is None or failed['skill_result']['status'] != 'failed'
            or failed['skill_result']['reason_code'] != 'proposal_scientific_revision_required'
            or source['invocation_id'] != invocation['invocation_id']
            or source['source_state_ref'] != invocation['source_state_ref']):
        raise StateStoreError('Record the generating execution and its real costs before requesting revision.')
    if any(view.read_object(ref).get('origin', {}).get('feedback_ref') == feedback_ref.as_dict()
           for _,ref in view.references('revision_requests')):
        raise StateStoreError('Scientific refusal already has its revision request.')
    parent = _escalation_parent(view, feedback)
    linked = _linked_consumer(view, invocation) or _review_consumer(view,invocation,draft_ref)
    if parent is not None and linked is not None:
        raise StateStoreError('Nested experiment revision requires its actual upstream method.')
    target = (invocation['inputs']['method_sha256'] if linked is None else
              linked[0]['output_bindings']['revision_sha256'])
    source_label = {'model_refusal':'The model explicitly requested scientific revision',
        'part_diagnostic':'Deterministic validation of a saved part requires scientific revision',
        'assembly_diagnostic':'Deterministic validation of the complete assembly requires scientific revision'}[source['source_kind']]
    target_label = ('current complete linked design' if linked[1]['schema_version']==LINKED_CONSUMER_SCHEMA
        else 'existing complete design through a new independent review; the expanded experiment is still absent') if linked is not None else 'upstream method'
    instructions = (source_label + '. '
        'Policy must choose whether to revise this ' + target_label + ', obtain evidence or pause. '
        'Preserve the research question and investment authorization; structural repair has no authority '
        'to change them. Source diagnostics: ' + diagnostic)
    # A linked producer may be retired while its outputs remain current in the
    # exact independent Review. Do not revive its node or relax public preview.
    report = (preview(view,target,instructions) if linked is None else dict(
        target_ref=view.reference('research_artifacts',target).as_dict(),
        execution_ref=linked[0]['execution_ref'],instructions=instructions))
    body = dict(schema_version=AUTONOMOUS_SCHEMA, source_state_ref=view.state_ref.as_dict(),
        target_ref=report['target_ref'], execution_ref=report['execution_ref'],
        instructions=report['instructions'], created_at=created_at,
        origin=dict(kind='proposal_generation', feedback_ref=feedback_ref.as_dict(),
            draft_ref=draft_ref.as_dict(), source_call_id=source_call_id,source_kind=source['source_kind']))
    if parent is not None:
        producer = read_skill_execution(view, ObjectRef.parse(report['execution_ref']))
        if producer['skill_invocation']['capability_id'] != 'proposal.method.design':
            raise StateStoreError('Nested experiment revision must target its method producer.')
        body['schema_version'] = NESTED_SCHEMA
        body['parent_ref'] = view.reference('revision_requests', parent['request_id']).as_dict()
        body['instructions'] += '\nUnresolved original experiment revision obligations (method completion does not fulfill them): ' + parent['instructions']
    if linked is not None:
        body['consumer'] = linked[1]
    return validate_request(dict(body, request_id='revision-' + digest(body)))


def record_autonomous_request(store, feedback_ref, draft_ref, *, created_at):
    from .turn_state import pending_turn
    if pending_turn(store.view()) is not None:
        raise StateStoreError('Resolve the active research request before another scientific revision.')
    value = autonomous_request(store.view(), feedback_ref, draft_ref, created_at=created_at)
    ref = store.put_object('revision_request', value)
    store.commit(store.head(), CommitBatch((StateUpdate('revision_requests',value['request_id'],ref),),
        audit_refs=(feedback_ref,draft_ref), reason='proposal_scientific_revision_requested'))
    return value


def record_pending_autonomous_request(store, *, created_at):
    """Complete the handoff after an interruption between failure and request commits."""
    from .output_feedback import feedbacks, feedback_applicable
    from .turn_state import pending_turn
    view = store.view()
    if pending_turn(view) is not None:
        return False
    recorded = {view.read_object(ref).get('origin', {}).get('feedback_ref', {}).get('sha256')
        for _,ref in view.references('revision_requests')}
    for feedback in feedbacks(view):
        if 'proposal_scientific_revision_required' not in feedback['errors'] or not feedback_applicable(view,feedback):
            continue
        feedback_ref = view.reference('output_feedback',feedback['feedback_id'])
        if feedback_ref.sha256 in recorded:
            continue
        if pending_requests(view):
            try:
                _escalation_parent(view, feedback)
            except StateStoreError:
                continue
        prepared=view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
        drafts = [ref for _,ref in view.references('proposal_escalations')
            if view.read_object(ref)['invocation_id']==prepared['invocation_id']]
        if len(drafts) != 1:
            raise StateStoreError('Scientific revision requires one authenticated source escalation.')
        record_autonomous_request(store, feedback_ref, drafts[0], created_at=created_at)
        return True
    return False


def choices(context):
    view = context.store.view
    selected = {view.read_object(ref)['request_id'] for _,ref in view.references('revision_selections')}
    result = []
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    for request in active_requests(view):
        returned=view.get('revision_supplement_returns',request['request_id']) if 'consumer' in request else None
        bounded_return=returned is not None and returned['status']!='coverage_reviewed'
        reviewing=request.get('consumer',{}).get('schema_version')==REVIEW_CONSUMER_SCHEMA
        review_done=None
        if reviewing:
            from .execution_state import read_skill_executions
            review_done=next((e for e in read_skill_executions(view)
                if e['skill_invocation']['plan_node_id']=='node-'+request['request_id']+'-review'
                and e['skill_result']['status']=='completed'),None)
        if request['request_id'] in selected and not bounded_return and not (review_done and review_done['skill_result']['outputs']['accepted']):
            from .resume_state import continuation_enabled
            owned = [n for n in nodes.values() if (selection := view.get('revision_selections', n['node_id']))
                     is not None and selection['request_id'] == request['request_id']]
            if (not continuation_enabled(view) or not owned
                    or any(n['state'] in {'pending', 'ready', 'verified'} for n in owned)):
                continue
        old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
        dependencies = request.get('consumer', {}).get('dependencies', nodes[old['plan_node_id']]['dependencies'])
        if any(nodes[key]['state'] != 'verified' for key in dependencies):
            continue
        preparing=request.get('consumer',{}).get('schema_version')=='edara.preparation-author-consumer/v1'
        if preparing:
            consumer=request['consumer']
            owner=nodes.get(consumer['continuation_node_id'])
            from .preparation_planning import blockers
            if (owner is None or owner['state'] not in {'pending','ready','verified'}
                    or blockers(view,consumer['capability_id'],consumer['inputs'])):
                continue
        strategies = (None,) if preparing else (() if review_done is not None else ('review',)) if reviewing else tuple(LINKED_STRATEGIES) if 'consumer' in request else (None,)
        for strategy in strategies:
            node = dict(node_id='node-' + request['request_id'] + ('' if strategy is None else '-'+strategy),
                capability_id=request['consumer']['capability_id'] if preparing else 'proposal.design.review' if reviewing else old['capability_id'], dependencies=dependencies, state='pending')
            if node['node_id'] in nodes:
                continue
            description = 'Requested local revision: ' + request['instructions']
            if returned is not None:
                description += '\nActual bounded evidence return (does not establish scientific sufficiency): '+json.dumps(returned,ensure_ascii=False,separators=(',',':'))
            if reviewing:
                description += '\nReview the existing design with the failed expansion, result Review and expansion intent. No new experiment exists and no new collection is authorized.'
            elif strategy is not None:
                description += '\nPolicy may choose '+strategy+' using the current complete linked design and independent Review.'
            result.append(dict(action_type='propose_plan_delta', capability_id=node['capability_id'],
                plan_node_id=node['node_id'], description=description
                + '\n<node>\n' + json.dumps(node) + '\n</node>\n<materials>\n'
                + json.dumps(['revision:' + request['request_id'] + (':' + strategy if strategy is not None else '')]) + '\n</materials>'))
        if bounded_return:
            result.append(dict(action_type='pause',capability_id='agent.control.pause',plan_node_id=dependencies[0],
                description='Evidence return remains insufficient; pause or choose a scientific revision. '+json.dumps(returned,ensure_ascii=False,separators=(',',':'))))
        if old['capability_id'].startswith('proposal.') and returned is None:
            from .discovery_planning import choices as discovery_choices
            for option in discovery_choices(context, after_shortlist=True):
                if option['capability_id'] != 'literature.query.plan':
                    continue
                result.append({**option, 'description': 'Supplement evidence for the requested revision: '
                    + request['instructions'] + '\n' + option['description'] + '\n<materials>\n'
                    + json.dumps(['supplement:' + request['request_id']]) + '\n</materials>'})
    return result


def node_request(view, node_id):
    from .plan_state import read_plan
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    found, seen, pending = {}, set(), [node_id]
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        from .work_successor import for_node
        successor = for_node(view, key)
        if successor is not None:
            parent_ref = successor['binding']['parent_ref']
            if parent_ref is not None:
                parent = view.read_object(ObjectRef.parse(parent_ref))
                found[parent['request_id']] = parent
                if parent.get('parent_ref') is not None:
                    ancestor = view.read_object(ObjectRef.parse(parent['parent_ref']))
                    found[ancestor['request_id']] = ancestor
            continue
        selected = view.get('revision_selections', key)
        if selected is not None:
            request = view.get('revision_requests', selected['request_id'])
            found[selected['request_id']] = request
            if request.get('parent_ref') is not None:
                parent = view.read_object(ObjectRef.parse(request['parent_ref']))
                found[parent['request_id']] = parent
        else:
            repair = view.get('repair_requests', key)
            if repair is not None:
                feedback = view.get('output_feedback', repair['feedback_id'])
                original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))['invocation']
                pending.append(original['plan_node_id'])
            else:
                pending.extend(nodes[key]['dependencies'])
    unresolved = {key:value for key,value in found.items()
                  if view.reference('revision_outcomes', key) is None}
    suspended = {r['parent_ref']['sha256'] for r in unresolved.values() if r.get('parent_ref') is not None}
    unresolved = {k:r for k,r in unresolved.items()
        if view.reference('revision_requests', k).sha256 not in suspended}
    if len(unresolved) > 1:
        raise StateStoreError('Revision execution has ambiguous request ancestry.')
    if unresolved:
        return next(iter(unresolved.values()))
    return max(found.values(), key=lambda value:value['source_state_ref']['sequence'], default=None)


def _supplement_selection(view, request, node_id):
    """Only an actual Policy supplement selection on this dependency path owns a return."""
    if request.get('schema_version') not in AUTONOMOUS_SCHEMAS or 'consumer' not in request:
        return None
    from .plan_state import read_plan
    nodes={n['node_id']:n for n in read_plan(view)['nodes']}
    found,seen,pending={},set(),[node_id]
    while pending:
        key=pending.pop()
        if key in seen: continue
        seen.add(key)
        selection=view.get('revision_selections',key)
        if selection is not None:
            if selection['request_id']==request['request_id'] and selection['purpose']=='supplement':
                found[key]=selection
        else:
            pending.extend(nodes[key]['dependencies'])
    if len(found)>1:
        raise StateStoreError('Scientific supplementation has ambiguous selected origins.')
    return next(iter(found.items())) if found else None


def _empty_search_terminal(workspace, call, queries, searches):
    """Distinguish an evaluated empty query from unavailable search providers."""
    from .discovery_planning import _search_retry_exhausted
    if not searches or any(e['skill_result']['outputs']['candidate_count'] for e in searches):
        return None
    groups={}
    for execution in searches:
        inputs=execution['skill_invocation']['inputs']
        receipt=workspace.read_json(execution['skill_result']['outputs']['search_receipt_sha256'])
        groups.setdefault((inputs['query_plan_sha256'],inputs['query_index']),[]).append(receipt)
    def empty(receipts):
        return any(not receipt['candidates'] and any(p['status'] in {'ok','completed','zero_results'}
            for p in receipt['provider_attempts']) for receipt in receipts)
    current=call['inputs']['query_plan_sha256']
    rows=[groups.get((current,index),[]) for index in range(len(workspace.read_json(current)['queries']))]
    if (rows and all(empty(receipts) or _search_retry_exhausted(receipts) for receipts in rows)
            and any(not empty(receipts) and _search_retry_exhausted(receipts) for receipts in rows)):
        return 'failed','provider_search_retries_exhausted'
    if len(queries)<3:
        return None
    for execution in queries:
        plan_sha=execution['skill_result']['outputs']['query_plan_sha256']
        if any(not empty(groups.get((plan_sha,index),[]))
                for index in range(len(workspace.read_json(plan_sha)['queries']))):
            return None
    return 'no_material','three_query_revisions_without_candidates'


def supplement_return_record(view, execution_ref, *, output_refs=()):
    execution=read_skill_execution(view,execution_ref)
    call,result=execution['skill_invocation'],execution['skill_result']
    request=invocation_request(view,call['invocation_id'])
    if (request is None or view.reference('revision_outcomes',request['request_id']) is not None
            or view.reference('revision_supplement_returns',request['request_id']) is not None):
        return None
    selected=_supplement_selection(view,request,call['plan_node_id'])
    if selected is None or call['capability_id'].startswith('proposal.'):
        return None
    capability=call['capability_id']; outputs=result['outputs']
    if result['status']=='completed':
        if capability not in {'evidence.coverage.inspect','literature.query.plan','literature.fulltext.acquire','literature.shortlist.verify','literature.search'}:
            return None
        positive_key={'literature.query.plan':'query_count','literature.fulltext.acquire':'acquired_count','literature.shortlist.verify':'readable_count','literature.search':'candidate_count'}.get(capability)
        if positive_key is not None and outputs.get(positive_key,0)>0:
            return None
    from .execution_state import read_skill_executions
    from .research_workspace_v2 import ResearchArtifactReadView
    from .evidence_planning import _coverage_accepted_pairs
    workspace=ResearchArtifactReadView(view,staged_refs=output_refs)
    history=read_skill_executions(view)
    own=[e for e in history if _supplement_selection(view,request,e['skill_invocation']['plan_node_id'])==selected]
    own.append(execution)
    outputs=result['outputs']; capability=call['capability_id']
    status=reason=None;coverage_ref=None;added=[];gaps=[];evidence_refs=[]
    if result['status']!='completed':
        status,reason='failed',result.get('reason_code') or 'supplement_execution_failed'
    elif capability=='evidence.coverage.inspect':
        coverage=workspace.read_json(outputs['coverage_sha256'])
        coverage_ref=next((r for r in output_refs if r.sha256==outputs['coverage_sha256']),None)
        if coverage_ref is None:
            raise StateStoreError('Evidence return lacks its actual coverage artifact.')
        baseline=set()
        for prior in history:
            c,r=prior['skill_invocation'],prior['skill_result']
            if (c['capability_id']=='evidence.coverage.inspect' and r['status']=='completed'
                    and c['source_state_ref']['sequence']<=selected[1]['source_state_ref']['sequence']):
                baseline.update(_coverage_accepted_pairs(workspace.read_json(r['outputs']['coverage_sha256'])))
        added=[list(pair) for pair in sorted(_coverage_accepted_pairs(coverage)-baseline)]
        gaps=[workspace.read_json(sha) for sha in coverage['open_gap_sha256']]
        evidence_refs=[ref.as_dict() for key,ref in view.references('evidence')
            if view.version_sequence('evidence',key)>selected[1]['source_state_ref']['sequence']]
        status='coverage_reviewed'
        reason=('reviewed_evidence_with_remaining_gaps' if gaps else 'reviewed_evidence_returned') if added else 'coverage_without_new_accepted_relations'
    elif capability=='literature.query.plan' and outputs.get('query_count')==0:
        status,reason='no_material','no_new_executable_query'
    elif capability=='literature.fulltext.acquire' and outputs.get('acquired_count')==0:
        status,reason='no_material','requested_fulltext_unavailable'
    elif capability=='literature.shortlist.verify' and outputs.get('readable_count')==0:
        status,reason='no_material','no_readable_source_after_review'
    elif capability=='literature.search' and outputs.get('candidate_count')==0:
        queries=[e for e in own if e['skill_invocation']['capability_id']=='literature.query.plan'
            and e['skill_result']['status']=='completed']
        searches=[e for e in own if e['skill_invocation']['capability_id']=='literature.search'
            and e['skill_result']['status']=='completed']
        terminal=_empty_search_terminal(workspace,call,queries,searches)
        if terminal is not None:
            status,reason=terminal
    if status is None: return None
    if status!='coverage_reviewed':
        gaps=[dict(question=request['instructions'],status='not_evaluated_no_reviewed_evidence')]
    calls=[]
    for key,ref in view.references('model_calls'):
        record=view.read_object(ref)
        source=view.read_object(ObjectRef.parse(record['request_ref']))
        if source['operation_id'].startswith(call['invocation_id']+':model:'):
            calls.append(ref.as_dict())
    return validate_supplement_return(dict(schema_version=SUPPLEMENT_RETURN_SCHEMA,request_id=request['request_id'],
        request_ref=view.reference('revision_requests',request['request_id']).as_dict(),
        selection_ref=view.reference('revision_selections',selected[0]).as_dict(),source_state_ref=view.state_ref.as_dict(),
        execution_ref=execution_ref.as_dict(),prepared_ref=view.reference('skill_invocations',call['invocation_id']).as_dict(),
        model_call_refs=calls,status=status,reason_code=reason,
        coverage_ref=None if coverage_ref is None else coverage_ref.as_dict(),evidence_refs=evidence_refs,
        added_relation_pairs=added,remaining_gaps=gaps))


def supplementing(view):
    from .plan_state import read_plan
    from .discovery_planning import proposal_recovery_nodes
    recovery = proposal_recovery_nodes(read_plan(view))
    from .policy_evidence_need import pending
    if recovery and pending(view):
        return True
    return bool(recovery) and any(view.read_object(ref)['purpose'] == 'supplement'
               and view.reference('revision_outcomes', view.read_object(ref)['request_id']) is None
               and (view.get('revision_supplement_returns',view.read_object(ref)['request_id']) or {}).get('status','coverage_reviewed')=='coverage_reviewed'
               for key, ref in view.references('revision_selections'))


def supplement_impact(view, execution, *, output_refs=()):
    call, result = execution['skill_invocation'], execution['skill_result']
    from .research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY
    if call['capability_id'] != EVIDENCE_COVERAGE_CAPABILITY or result['status'] != 'completed':
        return None
    from .policy_evidence_need import terminal_result
    terminal = terminal_result(view, node_id=call['plan_node_id'], capability=call['capability_id'], result=result,output_refs=output_refs)
    policy_evidence = terminal is not None and bool(terminal['evidence_refs'])
    if (call['capability_id'] != EVIDENCE_COVERAGE_CAPABILITY or result['status'] != 'completed'
            or (node_request(view, call['plan_node_id']) is None and not policy_evidence)):
        return None
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .research_impact import revision_impact
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    executions = read_skill_executions(view)
    bindings = [e for e in executions if e['skill_invocation']['capability_id'] == 'proposal.evidence.bind'
                and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified']
    return revision_impact(executions, nodes,
        [e['skill_result']['outputs']['evidence_view_sha256'] for e in bindings],
        replaced_nodes=[e['skill_invocation']['plan_node_id'] for e in bindings],
        producer_nodes=[e['skill_invocation']['plan_node_id'] for e in bindings], view=view)


def invocation_request(view, invocation_id):
    seen = set()
    while invocation_id not in seen:
        seen.add(invocation_id)
        prepared = view.get('skill_invocations', invocation_id)
        if prepared is None:
            return None
        node_id = prepared['invocation']['plan_node_id']
        repair = view.get('repair_requests', node_id)
        if repair is None:
            return node_request(view, node_id)
        feedback = view.get('output_feedback', repair['feedback_id'])
        original = view.read_object(ObjectRef.parse(feedback['prepared_ref']))
        invocation_id = original['invocation']['invocation_id']
    raise StateStoreError('Revision repair ancestry contains a cycle.')


def revision_context(view, request):
    """Read only the scientific sources already frozen by the revision request."""
    request = validate_request(request)
    if request['schema_version'] not in SCIENTIFIC_SCHEMAS:
        raise StateStoreError('Scientific revision context requires its bound findings.')
    origin = request['origin']
    view = view.at(StateRef.parse(request['source_state_ref']))
    from .evidence_need_context import materials
    shown = {origin['record_ref']['sha256'], *(ref['sha256'] for ref in origin['sources'].values())}
    return dict(
        record_ref=origin['record_ref'],
        record=view.read_object(ObjectRef.parse(origin['record_ref'])),
        sources={name: dict(ref=ref, value=view.read_object(ObjectRef.parse(ref)))
                 for name, ref in sorted(origin['sources'].items())},
        related_materials=[row for row in materials(view, ObjectRef.parse(origin['record_ref']))
                           if row['ref']['sha256'] not in shown])


def revision_system(view, invocation_id, system, *, role):
    from .scientific_authority import current_source_request, CAPABILITIES as SCIENCE_CAPABILITIES
    if current_source_request(view, invocation_id):
        if role not in {'proposer', 'scientific_reviewer'}:
            return system
        request = invocation_request(view, invocation_id)
        if request is None:
            return system
        producer = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))
        if producer['skill_invocation']['capability_id'] not in SCIENCE_CAPABILITIES:
            return system
        # Keep a directly targeted scientific obligation, but its old source
        # documents cannot replace the new operation's explicit current input.
        body = {k:request[k] for k in ('request_id','target_ref','instructions')}
        if request.get('origin', {}).get('kind') == 'scientific_feasibility':
            body['finding_ref'] = request['origin']['record_ref']
            body['original_source_refs'] = request['origin']['sources']
        return system + '\n\nDirect scientific revision obligation (references identify historical findings; assess the current input sources):\n' + json.dumps(body, ensure_ascii=True, sort_keys=True)
    if role != 'proposer':
        return system
    request = invocation_request(view, invocation_id)
    if request is None:
        return system
    label = ('Early scientific feasibility findings' if request['schema_version'] in SCIENTIFIC_SCHEMAS else 'Explicit preparation diagnosis (not a Reviewer rejection)' if request['schema_version'] == OPERATOR_PREPARATION_SCHEMA
             else 'Preparation contract completion request' if request['schema_version'] == PREPARATION_SCHEMA
             else 'Autonomous scientific revision request' if request['schema_version'] in AUTONOMOUS_SCHEMAS else 'Human revision request')
    fields = ('request_id', 'target_ref', 'instructions', 'origin') if request['schema_version'] in AUTONOMOUS_SCHEMAS else ('request_id', 'target_ref', 'instructions')
    if 'consumer' in request:
        fields = (*fields, 'consumer')
    body={k:request[k] for k in fields}
    if request['schema_version'] == SOURCE_SCIENTIFIC_SCHEMA:
        body['scientific_revision_context'] = revision_context(view, request)
    if request['schema_version'] in PREPARATION_SCHEMAS:
        body['current_scientific_target']=view.read_object(ObjectRef.parse(request['target_ref']))
    if request['schema_version'] == OPERATOR_PREPARATION_SCHEMA:
        body['diagnostic_origin'] = request['origin']
    if request['schema_version'] in AUTONOMOUS_SCHEMAS:
        from .proposal_scientific_source import scientific_revision_source
        body['failed_scientific_source']=scientific_revision_source(view,request)
        returned=view.get('revision_supplement_returns',request['request_id']) if 'consumer' in request else None
        if returned is not None:
            body['supplement_return']=returned
    if request.get('parent_ref') is not None:
        body['unresolved_parent'] = view.read_object(ObjectRef.parse(request['parent_ref']))
    children = [view.read_object(ref) for _,ref in view.references('revision_requests')
        if view.read_object(ref).get('parent_ref') == view.reference('revision_requests', request['request_id']).as_dict()]
    if children:
        from .proposal_scientific_source import scientific_revision_source
        body['prior_scientific_escalations'] = [scientific_revision_source(view, child) for child in children
            if child['schema_version'] in AUTONOMOUS_SCHEMAS]
        body['prior_preparation_requests'] = [child for child in children if child['schema_version'] in PREPARATION_SCHEMAS]
    encoded=(json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        if request['schema_version'] in AUTONOMOUS_SCHEMAS else json.dumps(body,ensure_ascii=True,sort_keys=True))
    return system + '\n\n' + label + ' (does not override source validity or scientific review):\n' + encoded


def derive_outcome(view, execution_ref, *, output_refs=()):
    execution = read_skill_execution(view, execution_ref)
    call, result = execution['skill_invocation'], execution['skill_result']
    request = invocation_request(view, call['invocation_id'])
    if (request is None or result['status'] != 'completed'
            or view.reference('revision_outcomes', request['request_id']) is not None):
        return None
    from .work_successor import for_node
    successor = for_node(view, call['plan_node_id'])
    if successor is not None:
        binding = successor['binding']
        if (call['capability_id'] != binding['capability_id'] or call['inputs'] != binding['inputs']
                or any(not isinstance(result['outputs'].get(k), str) or len(result['outputs'][k]) != 64
                       for k in binding['required_outputs'])):
            return None
        available = {ref.sha256 for ref in output_refs if ref.kind == 'research_artifact'}
        available.update(key for key, _ in view.references('research_artifacts'))
        if any(result['outputs'][k] not in result['output_artifact_sha256']
               or result['outputs'][k] not in available
               for k in binding['required_outputs']):
            return None
        parent = ObjectRef.parse(binding['parent_ref']) if binding['parent_ref'] else None
        if parent != view.reference('revision_requests', request['request_id']):
            return None
    if request.get('consumer',{}).get('schema_version')=='edara.preparation-author-consumer/v1':
        from .preparation_revision import consumer_outcome
        return consumer_outcome(view,request,execution_ref,execution)
    if (call['capability_id']=='proposal.design.review' and 'consumer' in request
            and _supplement_selection(view,request,call['plan_node_id']) is not None):
        returned=view.get('revision_supplement_returns',request['request_id'])
        if returned is None or returned['status']!='coverage_reviewed':
            raise StateStoreError('Scientific handoff requires the actual reviewed evidence return.')
        from .execution_state import read_skill_executions
        from .plan_state import read_plan
        from .research_impact import revision_impact
        nodes={n['node_id']:n for n in read_plan(view)['nodes']}
        return dict(schema_version=SUPPLEMENT_OUTCOME_SCHEMA,request_id=request['request_id'],
            execution_ref=execution_ref.as_dict(),replacements={},
            impact=revision_impact(read_skill_executions(view),nodes,[],producer_nodes=[],view=view),
            disposition='supplement_return_reviewed',
            return_ref=view.reference('revision_supplement_returns',request['request_id']).as_dict(),
            reviewed_inputs=dict(call['inputs']),accepted=result['outputs']['accepted'],
            new_experiment=call['inputs']['experiment_plan_sha256']!=request['consumer']['inputs']['experiment_plan_sha256'])
    if request.get('consumer',{}).get('schema_version')==REVIEW_CONSUMER_SCHEMA:
        if review_consumer_request(view,call['plan_node_id'])!=request or call['inputs']!=request['consumer']['inputs']:
            return None
        if call['capability_id']!='proposal.design.review' or result['outputs']['accepted']:
            return None
        from .execution_state import read_skill_executions
        from .plan_state import read_plan
        from .research_impact import revision_impact
        nodes={n['node_id']:n for n in read_plan(view)['nodes']}
        return dict(schema_version=REVIEW_OUTCOME_SCHEMA,request_id=request['request_id'],
            execution_ref=execution_ref.as_dict(),replacements={},
            impact=revision_impact(read_skill_executions(view),nodes,[],producer_nodes=[],view=view),
            disposition='independent_review_requires_revision',
            remaining_work=['No expanded experiment was produced; use the real review ledger for scientific revision.'])
    old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))
    if call['capability_id'] != old['skill_invocation']['capability_id']:
        return None
    replacements = {value:result['outputs'][key] for key,value in old['skill_result']['outputs'].items()
        if old['skill_spec']['output_schema'][key] == 'sha256' and key in result['outputs']
        and result['outputs'][key] != value}
    linked=request.get('consumer',{}).get('schema_version')==LINKED_CONSUMER_SCHEMA
    if linked:
        output_names={'candidate_sha256':'revised_candidate_sha256','method_sha256':'revised_method_sha256',
            'experiment_plan_sha256':'revised_experiment_sha256'}
        replacements={request['consumer']['inputs'][key]:result['outputs'][output]
            for key,output in output_names.items() if request['consumer']['inputs'][key]!=result['outputs'][output]}
        if request['target_ref']['sha256']!=result['outputs']['revision_sha256']:
            replacements[request['target_ref']['sha256']]=result['outputs']['revision_sha256']
    from .execution_state import read_skill_executions
    from .plan_state import read_plan
    from .research_impact import revision_impact
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    impact = revision_impact(read_skill_executions(view), nodes, replacements,
        replaced_nodes=[old['skill_invocation']['plan_node_id']],
        producer_nodes=None if linked else [old['skill_invocation']['plan_node_id']], view=view)
    return dict(schema_version=OUTCOME_SCHEMA, request_id=request['request_id'],
        execution_ref=execution_ref.as_dict(), replacements=replacements, impact=impact)


def validate_transition(view, batch):
    for update in batch.updates:
        if update.collection == 'revision_selections':
            selection = validate_selection(view.read_object(update.value))
            request = view.get('revision_requests', selection['request_id'])
            if (request is None or view.reference('revision_selections', update.key) is not None
                    or view.reference('revision_outcomes', selection['request_id']) is not None):
                raise StateStoreError('Revision selection requires an unresolved request and cannot be overwritten.')
    requests = [u for u in batch.updates if u.collection == 'revision_requests']
    outcomes = [u for u in batch.updates if u.collection == 'revision_outcomes']
    autonomous = [u for u in requests if view.read_object(u.value)['schema_version'] in AUTONOMOUS_SCHEMAS]
    preparation = [u for u in requests if u.value.object_schema == PREPARATION_SCHEMA]
    operator_preparation = [u for u in requests if u.value.object_schema == OPERATOR_PREPARATION_SCHEMA]
    scientific = [u for u in requests if u.value.object_schema in SCIENTIFIC_SCHEMAS]
    if scientific:
        from .scientific_revision import validate_transition as validate_scientific_revision
        if len(requests)!=1:raise StateStoreError('One scientific revision at a time.')
        validate_scientific_revision(view,batch,scientific[0])
    elif operator_preparation:
        from .preparation_revision import validate_operator_transition
        validate_operator_transition(view, batch, operator_preparation[0])
    elif preparation:
        from .preparation_revision import validate_transition as validate_preparation_revision
        if len(requests) != 1: raise StateStoreError('One preparation revision is allowed at a safe point.')
        validate_preparation_revision(view, batch, preparation[0])
    elif autonomous:
        from .turn_state import pending_turn
        from .model_recovery import active_calls
        if (len(requests) != 1 or batch.terminal or pending_turn(view) is not None
                or any(c['phase'] != 'committed' for _,c in active_calls(view))
                or any(u.collection != 'revision_requests' for u in batch.updates)):
            raise StateStoreError('Autonomous revision requires the completed failed operation and no active request.')
        update = autonomous[0]
        request = validate_request(view.read_object(update.value))
        expected = autonomous_request(view, ObjectRef.parse(request['origin']['feedback_ref']),
            ObjectRef.parse(request['origin']['draft_ref']), created_at=request['created_at'])
        if request != expected or update.key != request['request_id'] or view.reference('revision_requests',update.key) is not None:
            raise StateStoreError('Autonomous revision differs from its saved source refusal.')
    elif requests:
        from .turn_state import pending_turn
        from .model_recovery import active_calls
        control = view.get('run_control', 'current')
        if (control is None or control['status'] not in {'paused', 'completed'} or pending_turn(view) is not None
                or pending_requests(view) or any(c['phase'] != 'committed' for _,c in active_calls(view))):
            raise StateStoreError('Revision requires a durable idle pause or completion with no unresolved requests.')
        if len(requests) != 1 or batch.terminal:
            raise StateStoreError('Submit one revision request per paused state.')
        update = requests[0]
        request = validate_request(view.read_object(update.value))
        old = read_skill_execution(view, ObjectRef.parse(request['execution_ref']))['skill_invocation']
        expected = preview(view, request['target_ref']['sha256'], request['instructions'], execution_id=old['invocation_id'])
        if (request['source_state_ref'] != view.state_ref.as_dict() or request['target_ref'] != expected['target_ref']
                or request['execution_ref'] != expected['execution_ref'] or request['request_id'] != update.key
                or view.reference('revision_requests', update.key) is not None):
            raise StateStoreError('Revision request differs from its current preview.')
        allowed = {
            ('revision_requests', update.key), ('run_control', 'current'),
            *[(u.collection, u.key) for u in batch.updates if u.collection == 'control_events'],
            *[(u.collection, u.key) for u in batch.updates if u.collection == 'run_summaries'],
        }
        if {(u.collection,u.key) for u in batch.updates} != allowed:
            raise StateStoreError('Revision submission cannot modify research artifacts.')
        controls = [view.read_object(u.value) for u in batch.updates if u.collection == 'run_control']
        if len(controls) != 1 or controls[0]['status'] != 'paused' or controls[0]['reason_code'] != 'revision_requested':
            raise StateStoreError('Revision must atomically enter a pending paused state.')
    expected_returns = {}
    for update in batch.updates:
        if update.collection == 'executions':
            returned=supplement_return_record(view,update.value,output_refs=batch.audit_refs)
            if returned is not None:
                expected_returns[returned['request_id']]=returned
    returns=[u for u in batch.updates if u.collection=='revision_supplement_returns']
    if ({u.key:view.read_object(u.value) for u in returns}!=expected_returns
            or any(view.reference('revision_supplement_returns',u.key) is not None for u in returns)):
        raise StateStoreError('Scientific supplementation return differs from its actual terminal execution.')
    expected_outcomes = {}
    for update in batch.updates:
        if update.collection == 'executions':
            outcome = derive_outcome(view, update.value, output_refs=batch.audit_refs)
            if outcome is not None:
                expected_outcomes[outcome['request_id']] = outcome
    if {u.key:view.read_object(u.value) for u in outcomes} != expected_outcomes:
        raise StateStoreError('Revision outcome differs from its actual execution and dependency impact.')
    if any(view.reference('revision_outcomes', u.key) is not None for u in outcomes):
        raise StateStoreError('Revision outcomes cannot be overwritten.')
