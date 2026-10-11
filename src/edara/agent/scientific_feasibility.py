"""Native Policy choices and admission for prospective scientific feasibility."""
import json
from .store_v2 import ObjectRef, StateRef, StateStoreError, digest
from .scientific_authority import CAPABILITIES as BASE_CAPABILITIES, enabled
from .scientific_dialogue import CAPABILITIES as DIALOGUE_CAPABILITIES
CAPABILITIES = (*BASE_CAPABILITIES, *DIALOGUE_CAPABILITIES)
from . import scientific_definition as contract
from .preparation import artifact_sha256

SELECTION = 'edara.scientific-feasibility-selection/v1'
COLLECTION = 'scientific_selections'


def sources_for(view, method_ref):
    from .preparation_planning import artifact
    from .task_state import read_task_root
    method = view.read_object(method_ref)
    topic = read_task_root(view)['initial_input_capsules']
    if len(topic) != 1:
        raise StateStoreError('Feasibility requires the exact original research goal.')
    return dict(goal=topic[0], method=method_ref.as_dict(),
        hypothesis=artifact(view, method['candidate_sha256'])[0].as_dict(),
        evidence=artifact(view, method['evidence_view_sha256'])[0].as_dict())


def records(view, sources):
    """Only successful native executions can establish scientific provenance."""
    from .execution_state import read_skill_executions
    result = {}
    from .proposal_rubrics_native import scientific_binding
    binding = scientific_binding(view, sources)
    for execution in read_skill_executions(view):
        call, done = execution['skill_invocation'], execution['skill_result']
        if call['capability_id'] not in BASE_CAPABILITIES or done['status'] != 'completed':
            continue
        original = view.get('research_artifacts', call['inputs']['input_sha256'])
        if original is None or original['sources'] != sources:
            continue
        if {k: original[k] for k in ('proposal_rubrics', 'author_alignments') if k in original} != binding:
            continue
        record = view.get('research_artifacts', done['outputs']['record_sha256'])
        if record is not None:
            result[call['capability_id']] = (record, call, original)
    return result


def issues_for(view, sources):
    found = records(view, sources)
    definition = found.get('science.define')
    if definition is None:
        return [dict(code='scientific_definition_missing', owner='method', source='method', path='/',
            message='Author must state the scientific definition before paid preparation.')]
    values = {name:view.read_object(ObjectRef.parse(ref)) for name, ref in sources.items()}
    issues = contract.diagnostics(definition[0], values)
    if issues:
        return issues
    review = found.get('science.review')
    from .scientific_dialogue import current
    discussion=current(view,sources,definition[0],review[0] if review is not None else None)
    if discussion is not None and discussion['terminal'] is not None:
        verdict=discussion['terminal'][1]['payload']
        if verdict['outcome'] not in {'pass','accept_limited'}:return verdict['issues']
    if (review is None or review[0]['definition_sha256'] != artifact_sha256(definition[0])
            or review[0]['input_sha256'] != definition[0]['input_sha256']):
        return [dict(code='scientific_feasibility_missing', owner='method', source='definition', path='/',
            message='Current scientific materials require an independent feasibility Review.')]
    if discussion is not None and discussion['terminal'] is not None:
        verdict=discussion['terminal'][1]['payload']
        return [] if verdict['outcome'] in {'pass','accept_limited'} else verdict['issues']
    return review[0]['issues']



def preparation_source_issues(view,ref):
    from .preparation_planning import artifact
    source=view.read_object(ref)
    if source['schema_version']=='edara.resource-preparation-requirement/v1':
        from .resource_selection import requirement_sources
        return [] if any(source_ref==ref for source_ref,_,_ in requirement_sources(view)) else [dict(
            code='resource_author_source_missing',owner='method',source='resource',path='/',message='Resource requirements require their original native author execution.')]
    method=ref if source['schema_version'].startswith('edara.method-design/') else artifact(view,source['method_sha256'])[0]
    result=issues_for(view,sources_for(view,method))
    if result:return result
    if method!=ref:
        declared=view.read_object(method).get('preparation_requirements',[])
        if any(r not in declared for r in source.get('preparation_requirements',[])):
            result.append(dict(code='preparation_definition_not_reviewed',owner='method',source='experiment',
                path='/preparation_requirements',message='New preparation rules require an upstream author definition and feasibility review.'))
    return result


def blockers(view, capability, inputs):
    if not enabled(view) or capability in CAPABILITIES:
        return []
    from .preparation_planning import methods, artifact
    protected = {'preparation.generate','preparation.review','preparation.run','preparation.verify',
        'proposal.experiment.design','proposal.experiment.minimum.design','proposal.design.review',
        'proposal.execution_card.compile'}
    if capability not in protected:
        return []
    if capability.startswith('preparation.'):
        spec = artifact(view, inputs['spec_sha256'])[1]
        ref = ObjectRef.parse(spec['source_ref'])
        source = view.read_object(ref)
        issues=preparation_source_issues(view,ref)
        return [dict(reason='scientific_feasibility_required',source_ref=ref.as_dict(),diagnostics=issues)] if issues else []
    else:
        targets = methods(view, inputs)
    result = [dict(reason='scientific_feasibility_required', source_ref=ref.as_dict(), diagnostics=issues)
        for ref, source in targets if source['schema_version'].startswith('edara.method-design/')
        if (issues:=issues_for(view, sources_for(view, ref)))]
    if not result and capability=='proposal.design.review':
        from .scientific_preflight import report
        # Candidate traversal also checks method-only ancestor bindings. Run
        # preflight on each actual complete experiment, not on an absent input.
        for _, source in targets:
            if not source.get('method_sha256'):
                continue
            actual=report(view,source)
            if actual:
                result.append(dict(reason='execution_preflight_required',diagnostics=actual))
    return result


def available(context):
    view = context.store.view
    if not enabled(view):
        return []
    from .research_revision import active_requests
    pending = active_requests(view)
    from .preparation_resources import active_designs
    result = []
    for ref, node, method in active_designs(view):
        if not method['schema_version'].startswith('edara.method-design/'):
            continue
        if any(r['target_ref']['sha256'] == ref.sha256 for r in pending):
            continue
        sources = sources_for(view, ref)
        found = records(view, sources)
        if 'science.define' not in found:
            capability, definition = 'science.define', '0'*64
            data = dict(schema_version=contract.INPUT, sources=sources, experiment_commitment=None)
            from .proposal_rubrics_native import scientific_binding
            binding = scientific_binding(view, sources)
            if binding:
                data.update(schema_version=contract.INPUT_V2, **binding)
            deps = [node['node_id']]
        else:
            record, call, data = found['science.define']
            values = {k:view.read_object(ObjectRef.parse(r)) for k,r in sources.items()}
            if contract.diagnostics(record, values):
                continue
            if 'science.review' in found:
                from .scientific_dialogue import available as dialogue_available
                reviewed,review_call,_=found['science.review']
                row=dialogue_available(view,sources,record,reviewed,data,review_call['plan_node_id'])
                if row is not None and view.get(COLLECTION,row['node_id']) is None:result.append(row)
                continue
            from .scientific_dialogue import current as dialogue_current
            discussion=dialogue_current(view,sources)
            if (discussion is not None and discussion['terminal'] is not None
                and discussion['terminal'][1]['payload']['outcome'] not in {'pass','accept_limited'}):
                continue
            capability, definition = 'science.review', artifact_sha256(record)
            deps = [call['plan_node_id']]
        identity = dict(sources=sources, capability=capability, definition=definition)
        if data['schema_version'] == contract.INPUT_V2:
            identity.update({k: data[k] for k in ('proposal_rubrics', 'author_alignments')})
        key = digest(identity)
        name = 'node-science-' + key
        if view.get(COLLECTION, name) is not None:
            continue
        result.append(dict(node_id=name, key=key, capability_id=capability, input=data,
            definition_sha256=definition, dependencies=deps))
    return result[:1]


def candidates(context):
    result = []
    from .experiment_commitment import SCHEMA
    for row in available(context):
        node = {k:row[k] for k in ('node_id','capability_id','dependencies')}
        node['state'] = 'pending'
        action = dict(action_type='propose_plan_delta', capability_id=row['capability_id'],
            plan_node_id=row['node_id'], description='Establish current scientific feasibility before preparation.'
            +'\n<node>\n'+json.dumps(node,sort_keys=True)+'\n</node>\n<materials>\n'
            +json.dumps(['science:'+row['key']])+'\n</materials>')
        if row['capability_id'] == 'science.define':
            action.update(experiment_commitment_schema=SCHEMA, commitment_materials=dict(
                candidate_sha256=row['input']['sources']['hypothesis']['sha256'],
                method_sha256=row['input']['sources']['method']['sha256']))
        result.append(action)
    return result


def validate_selection(row):
    from .resources import exact
    exact(row, {'schema_version','source_state_ref','turn_ref','input','capability_id',
                'definition_sha256','dependencies','research_intent'}, 'science selection')
    if row['schema_version'] != SELECTION or row['capability_id'] not in CAPABILITIES:
        raise StateStoreError('Unknown scientific selection.')
    StateRef.parse(row['source_state_ref']); ObjectRef.parse(row['turn_ref'])
    if row['capability_id'] in DIALOGUE_CAPABILITIES:
        from .scientific_dialogue import validate_input
        validate_input(row['input'])
    else:
        contract.validate_input(row['input'])
    return row


def selection(view, turn):
    from .native_routing import native_routing_context
    from .parameterized_planning import turn_materials
    source = view.at(StateRef.parse(turn['source_state_ref']))
    rows = [r for r in available(native_routing_context(source))
            if turn_materials(view,turn) == ['science:'+r['key']]]
    if len(rows) != 1 or turn['policy_decision']['add_nodes'][0]['node_id'] != rows[0]['node_id']:
        raise StateStoreError('Scientific choice is not the captured Policy candidate.')
    row = rows[0]
    data = dict(row['input'])
    if row['capability_id'] == 'science.define':
        from .experiment_commitment import validate_commitment
        data['experiment_commitment'] = validate_commitment(turn['policy_decision']['experiment_commitment'])
    return validate_selection(dict(schema_version=SELECTION, source_state_ref=source.state_ref.as_dict(),
        turn_ref=view.reference('turn_decisions',turn['turn_id']).as_dict(), input=data,
        capability_id=row['capability_id'], definition_sha256=row['definition_sha256'],
        dependencies=row['dependencies'], research_intent=turn['policy_decision']['research_intent']))


def inputs(view,node):
    row = validate_selection(view.get(COLLECTION,node['node_id']))
    if node['capability_id'] != row['capability_id'] or node['dependencies'] != row['dependencies']:
        raise StateStoreError('Scientific invocation differs from selected inputs.')
    return dict(input_sha256=artifact_sha256(row['input']), definition_sha256=row['definition_sha256'])


def _source_revision_turn(kernel, plan, findings, shared):
    """A source-bound operator repair may revise its Method, not approve it."""
    manifest = getattr(kernel.context.store, 'source_manifest', None)
    repair_routing = True
    selected_repair_routing = True
    if manifest is not None and 'package_sources' in manifest:
        from .runtime import package_sources
        current = package_sources()['agent/scientific_feasibility.py']
        saved = manifest['package_sources'].get('agent/scientific_feasibility.py')
        if saved not in {current, '6f503eb464dc0c95318ddb0b6c32ed08bd646ff016e0ff8d7ee3dfcddde34676',
                         '74b08cd1d3215358ec7655eaae5f4652467c51cc734a1aa4b39c8779a060e068'}:
            return None  # Saved stop menus retain their original priority.
        repair_routing = saved != '6f503eb464dc0c95318ddb0b6c32ed08bd646ff016e0ff8d7ee3dfcddde34676'
        selected_repair_routing = saved == current
    from .research_revision import active_requests, node_request, feedback_request, SCHEMA
    requests = active_requests(kernel.context.store.view)
    if len(requests) != 1 or requests[0]['schema_version'] != SCHEMA:
        return None
    request = requests[0]
    if not any(request['target_ref'] == sources.get('method') and any(i['owner']=='engineering' for i in issues)
               for sources, _, issues in findings):
        return None
    def owns(owner):
        return owner is not None and owner['request_id']==request['request_id']
    turn = kernel.prepare_revision_turn(plan)
    if turn is None and selected_repair_routing:
        from .preparation_planning import node_blockers
        from .kernel_types import PreparedAgentTurn
        for node in plan['nodes']:
            if node['state']!='ready' or node['capability_id']!='proposal.method.design':continue
            repair = kernel.context.store.view.get('repair_requests',node['node_id'])
            if repair is None or not owns(feedback_request(kernel.context.store.view,repair['feedback_id'])):continue
            if node_blockers(kernel.context,node):continue
            turn = PreparedAgentTurn(plan_node=node,legal_actions=(),
                auto_action=dict(action_type='execute_skill',capability_id=node['capability_id'],
                    plan_node_id=node['node_id'],description='Execute the repair already selected for this revision.'),
                auto_rule_id='policy-selected-revision-repair-v1',**shared)
            break
    if turn is None and repair_routing:
        from .output_feedback import repair_choices
        from .atomization_planning import selected_materials
        from .parameterized_planning import catalogue
        from .kernel_types import PreparedAgentTurn
        drafts = [a for a in repair_choices(kernel.context)
            if a['capability_id']=='proposal.method.design' and owns(feedback_request(
                kernel.context.store.view, selected_materials(a)[0].removeprefix('repair:')))]
        if drafts:
            actions, materials = catalogue(drafts)
            actions.append(dict(action_type='pause',capability_id='agent.control.pause',
                plan_node_id=plan['nodes'][0]['node_id'],description='Pause the source-bound Method repair.'))
            turn = PreparedAgentTurn(plan_node=plan['nodes'][0],materials=materials,
                legal_actions=tuple(dict(action_id=kernel._legal_id(a),**a) for a in actions),**shared)
    if turn is None:return None
    if turn.auto_action is not None:
        action = turn.auto_action
        return turn if (action['capability_id']=='proposal.method.design' and owns(
            node_request(kernel.context.store.view, action['plan_node_id']))) else None
    materials = []
    for row in turn.materials or ():
        ids = row['binding']['material_ids']
        if row['capability_id']!='proposal.method.design' or len(ids)!=1:continue
        if ids == ['revision:'+request['request_id']] or (ids[0].startswith('repair:') and owns(
                feedback_request(kernel.context.store.view,ids[0].removeprefix('repair:')))):
            materials.append(row)
    if not materials:return None
    from dataclasses import replace
    return replace(turn,materials=tuple(materials),legal_actions=tuple(a for a in turn.legal_actions
        if a['action_type']=='pause' or a['capability_id']=='proposal.method.design'))


def prepare_turn(kernel, plan):
    if kernel.context is None or not enabled(kernel.context.store.view):
        return None
    from .kernel_types import PreparedAgentTurn
    from .research_autonomy import derive_research_obligation_state, obligation_state_sha256
    obligations = derive_research_obligation_state(plan)
    shared = dict(obligation_state=obligations, obligation_state_sha256=obligation_state_sha256(obligations))
    ready = [n for n in plan['nodes'] if n['state']=='ready' and n['capability_id'] in CAPABILITIES]
    if ready:
        node=ready[0]
        return PreparedAgentTurn(plan_node=node, legal_actions=(), auto_rule_id='policy-selected-science/v1',
            auto_action=dict(action_type='execute_skill',capability_id=node['capability_id'],
                plan_node_id=node['node_id'],description='Execute the Policy-selected scientific definition or independent feasibility Review.'), **shared)
    # Keep bounded output repair in the scientific stage; otherwise local
    # preparation choices hide the generic repair menu below this stage.
    from .output_feedback import repair_choices
    drafts = [a for a in repair_choices(kernel.context) if a['capability_id'] in CAPABILITIES]
    if not drafts:
        drafts = candidates(kernel.context)
    if not drafts:
        from .scientific_dialogue import stop_findings
        discussion_stops=stop_findings(kernel.context.store.view)
        if discussion_stops:
            from .policy_evidence_need import choices as evidence_choices,pending
            if pending(kernel.context.store.view):return None
            options=evidence_choices(kernel.context) if all(s['outcome']=='missing_evidence' for s in discussion_stops) else []
            options.append(dict(action_type='pause',capability_id='agent.control.pause',plan_node_id=plan['nodes'][0]['node_id'],
                description='Finite scientific dialogue reached its explicit stop: '+json.dumps(discussion_stops,ensure_ascii=False)))
            return PreparedAgentTurn(plan_node=plan['nodes'][0],legal_actions=tuple(dict(action_id=kernel._legal_id(a),**a) for a in options),
                diagnostics=dict(scientific_dialogue_stop=discussion_stops),**shared)
    if not drafts:
        from .scientific_revision import findings,mixed_budget_revision
        current_findings = findings(kernel.context.store.view)
        stops=[i for _,_,issues in current_findings if not mixed_budget_revision(issues)
            for i in issues if i['owner'] in {'engineering','budget'}]
        if not stops:return None
        if all(i['owner']=='engineering' for i in stops):
            revision = _source_revision_turn(kernel, plan, current_findings, shared)
            if revision is not None:return revision
        action=dict(action_type='pause',capability_id='agent.control.pause',plan_node_id=plan['nodes'][0]['node_id'],
            description='Resolve the actual capability or budget gap before further paid work: '+json.dumps(stops,ensure_ascii=False))
        return PreparedAgentTurn(plan_node=plan['nodes'][0],legal_actions=(dict(action_id=kernel._legal_id(action),**action),),
            diagnostics=dict(scientific_stop_findings=stops),**shared)
    from .parameterized_planning import catalogue
    actions, materials = catalogue(drafts)
    for action in actions:
        original = next(d for d in drafts if d['capability_id']==action['capability_id'])
        if 'experiment_commitment_schema' in original:
            action.update({k:original[k] for k in ('experiment_commitment_schema','commitment_materials')})
    actions.append(dict(action_type='pause',capability_id='agent.control.pause',
        plan_node_id=plan['nodes'][0]['node_id'],description='Pause without paying for unassessed preparation.'))
    return PreparedAgentTurn(plan_node=plan['nodes'][0],legal_actions=tuple(
        dict(action_id=kernel._legal_id(a),**a) for a in actions),materials=materials,**shared)


class Coordinator:
    capability_ids = frozenset(CAPABILITIES)
    def reduce_execution(self,context,execution):
        from .capability_routing import CapabilityReduction
        return CapabilityReduction()


def validate_transition(view,batch):
    for update in batch.updates:
        if update.collection == COLLECTION:
            row=validate_selection(view.read_object(update.value))
            turn=view.read_object(ObjectRef.parse(row['turn_ref']))
            if row != selection(view,turn) or view.reference(COLLECTION,update.key) is not None:
                raise StateStoreError('Scientific selection changed its Policy provenance.')
            if not any(u.collection=='turn_outcomes' and u.key==turn['turn_id'] for u in batch.updates):
                raise StateStoreError('Scientific selection must commit with the Policy decision.')
            if not any(u.collection=='research_artifacts' and u.value.sha256==artifact_sha256(row['input']) for u in batch.updates):
                raise StateStoreError('Scientific selection lacks its immutable inputs.')


def validate_execution(view,batch):
    from .execution_state import read_skill_execution
    refs={r.sha256:r for _,r in view.references('research_artifacts')}
    refs.update({r.sha256:r for r in batch.audit_refs})
    refs.update({u.value.sha256:u.value for u in batch.updates if u.collection=='research_artifacts'})
    def read(sha):
        ref=refs.get(sha)
        if ref is None or ref.kind!='research_artifact':
            raise StateStoreError('Scientific record is outside the native input/output set.')
        return view.read_object(ref)
    for update in batch.updates:
        if update.collection!='executions':continue
        row=read_skill_execution(view,update.value)
        call,done=row['skill_invocation'],row['skill_result']
        if call['capability_id'] not in CAPABILITIES or done['status']!='completed':continue
        if call['capability_id'] in DIALOGUE_CAPABILITIES:
            from .scientific_dialogue_skills import validate_execution as validate_dialogue
            validate_dialogue(view,batch,call,done,read)
            continue
        data=contract.validate_input(read(call['inputs']['input_sha256']))
        from .proposal_rubrics_native import scientific_binding
        if {k: data[k] for k in ('proposal_rubrics', 'author_alignments') if k in data} != scientific_binding(view, data['sources']):
            raise StateStoreError('Scientific execution changed its frozen Rubrics or native author coverage.')
        record=read(done['outputs']['record_sha256'])
        if record['input_sha256']!=call['inputs']['input_sha256']:
            raise StateStoreError('Scientific result changed its frozen material.')
        sources={k:view.read_object(ObjectRef.parse(r)) for k,r in data['sources'].items()}
        receipt=read(record['model_receipt_sha256'])
        if record['model_receipt_sha256'] not in done['output_artifact_sha256']:
            raise StateStoreError('Scientific result lacks its actual model receipt.')
        if call['capability_id']=='science.define':
            contract.validate_definition(record)
            if record['experiment_commitment']!=data['experiment_commitment'] or receipt['role']!='research_proposer':
                raise StateStoreError('Scientific author changed Policy allocation or authorship.')
            passed=not contract.diagnostics(record,sources)
        else:
            contract.validate_review(record)
            newer = data['schema_version'] == contract.INPUT_V2
            if (record['schema_version'] == contract.REVIEW_V2) != newer:
                raise StateStoreError('Scientific review version differs from its frozen input.')
            if newer:
                from .proposal_rubrics_native import assessment
                if record['assessment'] != assessment(data, call['inputs']['definition_sha256'],
                        record['model_receipt_sha256'], record['assessment']['ratings']):
                    raise StateStoreError('Scientific ratings changed their actual material bindings.')
            definition=contract.validate_definition(read(call['inputs']['definition_sha256']))
            if (record['definition_sha256']!=call['inputs']['definition_sha256']
                    or definition['input_sha256']!=record['input_sha256']
                    or contract.diagnostics(definition,sources) or receipt['role']!='research_reviewer'):
                raise StateStoreError('Feasibility Review bypassed its exact clean author definition.')
            contract.check_issue_paths(record['issues'],dict(sources,definition=definition))
            original=read(definition['model_receipt_sha256'])
            if (original['endpoint_id'],original['configured_model'])==(receipt['endpoint_id'],receipt['configured_model']):
                raise StateStoreError('Feasibility Review is not independent of the author.')
            passed=record['outcome']=='pass'
        from .model_transport import research_request_sha256
        from .output_composition import effective_payload
        consumed={u.key for u in batch.updates if u.collection=='model_calls'}
        for u in batch.updates:
            if u.collection=='output_reuses':
                reuse=view.read_object(u.value)
                if reuse['invocation_id']==call['invocation_id'] and reuse['receipt_ref']['sha256']==record['model_receipt_sha256']:
                    consumed.add(reuse['call_id'])
        payloads=[]
        for key in consumed:
            saved=view.get('model_calls',key)
            request=view.read_object(ObjectRef.parse(saved['request_ref']))
            if research_request_sha256(request['model_identity'],request['messages'])==receipt['request_sha256']:
                payloads.append(effective_payload(view,key,batch.audit_refs))
        fields=(set(contract.DEFINITION_FIELDS)-{'experiment_commitment'} if call['capability_id']=='science.define'
                else {'outcome','issues','rationale'})
        expected_payload = {k:record[k] for k in fields}
        if call['capability_id']=='science.review' and record['schema_version']==contract.REVIEW_V2:
            expected_payload['ratings'] = record['assessment']['ratings']
        if payloads!=[expected_payload]:
            raise StateStoreError('Scientific record differs from its actual consumed model answer.')
        if passed!=done['outputs']['passed']:
            raise StateStoreError('Scientific result contradicts its findings.')
