"""Concrete Policy information needs routed through the existing evidence pipeline."""
from .store_v2 import StateStoreError, digest
from edara.errors import ArtifactValidationError

SCHEMA = 'edara.policy-evidence-need/v1'
SCHEMA_V2 = 'edara.policy-evidence-need/v2'
REVIEW_PROGRESS_SCHEMA = 'edara.review-evidence-progress/v1'
INSTRUCTION = ('For an action declaring evidence_need_schema return evidence_need with schema_version '
    'edara.policy-evidence-need/v1, question, purpose, target_field, cost_limit_microusd, completion_conditions. '
    'Select target_field from need_fields. State a concrete answerable question and how its answer changes '
    'the bound material. cost_limit_microusd is a positive allocation within remaining funds; '
    'completion_conditions is a nonempty list. A request returns both new evidence and unresolved limits. '
    'Changing request wording does not renew its recovery allowance. Evidence limits never imply scientific acceptance.')
INSTRUCTION_V2 = INSTRUCTION + (' '
    'When the action declares edara.policy-evidence-need/v2, use that version and also supply focused_issue_ids '
    'selected from need_issue_ids (nonempty when opinions are offered). Keep a joint scientific opinion intact. '
    'The v2 cost allocation is planning information; the shared campaign USD ceiling remains binding.')


def validate(value, *, fields=None, remaining=None, schema=None, issue_ids=None):
    required = {'schema_version','question','purpose','target_field','cost_limit_microusd','completion_conditions'}
    version = value.get('schema_version') if isinstance(value, dict) else None
    if version == SCHEMA_V2:
        required.add('focused_issue_ids')
    if not isinstance(value, dict) or set(value) != required or version not in {SCHEMA, SCHEMA_V2} or (schema and version != schema):
        raise ArtifactValidationError('Policy evidence need fields differ.')
    if version == SCHEMA_V2:
        ids = value['focused_issue_ids']
        if (not isinstance(ids, list) or any(not isinstance(i, str) for i in ids)
                or len(ids) != len(set(ids)) or (issue_ids is not None and not set(ids) <= set(issue_ids))
                or (issue_ids and not ids)):
            raise ArtifactValidationError('Evidence need focus differs from the original open opinions.')
    for key in ('question','purpose','target_field'):
        if not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > 8192:
            raise ArtifactValidationError('Evidence need requires a concrete ' + key + '.')
    if fields is not None and value['target_field'] not in fields:
        raise ArtifactValidationError('Evidence need targets a field outside its bound material.')
    if type(value['cost_limit_microusd']) is not int or value['cost_limit_microusd'] <= 0:
        raise ArtifactValidationError('Evidence need requires a positive cost allocation.')
    if remaining is not None and value['cost_limit_microusd'] > remaining:
        raise ArtifactValidationError('Evidence need allocation exceeds remaining funds.')
    conditions=value['completion_conditions']
    if (not isinstance(conditions,list) or not conditions or len(conditions)>32
            or any(not isinstance(x,str) or not x.strip() or len(x)>2048 for x in conditions)):
        raise ArtifactValidationError('Evidence need completion conditions differ.')
    return dict(value)


def modern(request):
    return request is not None and request.get('budget_scope',{}).get('schema_version') in {SCHEMA, SCHEMA_V2}


def developing(request):
    return request is not None and request.get('budget_scope',{}).get('schema_version') == SCHEMA_V2


def development_enabled(view):
    from .proposal_consumer import joint
    from .research_work_policy import effective
    return joint(view) and effective(view) is not None


def pending(view):
    return [view.read_object(ref) for key,ref in view.references('research_requests')
        if modern(view.read_object(ref)) and view.reference('research_request_parent_returns',key) is None]


def fields_for(value):
    return sorted(k for k in value if k not in {'schema_version','revision','status','created_at'}
                  and not k.endswith(('_sha256','_id','_ref')))


def bind_option(view, action, sha, *, schema=None):
    ref=view.reference('research_artifacts',sha)
    if ref is None:
        raise StateStoreError('Evidence need target is not committed.')
    schema = schema or (SCHEMA_V2 if development_enabled(view) else SCHEMA)
    fields = available_fields(view,ref,schema=schema)
    extra = {}
    if schema == SCHEMA_V2:
        from .evidence_need_context import open_issues
        extra['need_issue_ids'] = [i['issue_id'] for i in open_issues(view.read_object(ref),view=view)]
    return dict(action,evidence_need_schema=schema,need_target_sha256=sha,need_fields=fields,**extra)


def choices(context):
    from .experiment_commitment import enabled
    from .task_control import active_direction, research_request_action
    from .research_capability_routing import execution_history
    from .proposal_capability_routing import PROPOSAL_PRIMARY_OUTPUT
    view=context.store.view
    if not enabled(view) or active_direction(view) is None or pending(view):
        return []
    if any(n['state'] in {'ready','pending'} for n in context.plan['nodes']):
        return []
    active={n['node_id'] for n in context.plan['nodes'] if n['state']=='verified'}
    stable={'proposal.hypothesis.compose','proposal.hypothesis.rival.expand','proposal.method.design',
            'proposal.design.review','paper.review'}
    from .scientific_dialogue import enabled as dialogue_enabled, CAPABILITIES as DIALOGUE_CAPABILITIES
    if dialogue_enabled(view):stable.update({'science.define','science.review',*DIALOGUE_CAPABILITIES})
    done=[e for e in execution_history(context.store) if e['skill_invocation']['plan_node_id'] in active
          and e['skill_invocation']['capability_id'] in stable and e['skill_result']['status']=='completed']
    if not done:
        return []
    source=done[-1]
    cap=source['skill_invocation']['capability_id']
    key='record_sha256' if cap.startswith('science.') else PROPOSAL_PRIMARY_OUTPUT[cap]
    sha=source['skill_result']['outputs'][key]
    # One request opportunity per unchanged scientific material. Revisions can
    # create another opportunity, but the stable field allowance remains shared.
    if not development_enabled(view) and any(view.read_object(ref).get('target_artifact_sha256')==sha for _,ref in view.references('research_requests')):
        return []
    option=research_request_action(plan_node_id=source['skill_invocation']['plan_node_id'],request_kind='evidence_need',
        question='State the specific missing information in evidence_need.',
        purpose='Resolve an information need at this scientific checkpoint.',
        description='Optionally request bounded literature evidence for this committed material; specify the question, use and return conditions.')
    option=bind_option(view,option,sha)
    return [option] if option['need_fields'] else []


def request_parameters(view, turn):
    selected=turn['selected_action']
    if not selected.get('evidence_need_schema'):
        return {}
    from .task_control import active_direction
    value=validate(turn['policy_decision']['evidence_need'], fields=selected['need_fields'],
                   schema=selected['evidence_need_schema'], issue_ids=selected.get('need_issue_ids'))
    ref=view.reference('research_artifacts',selected['need_target_sha256'])
    if ref is None or available_fields(view,ref,schema=value['schema_version']) != selected['need_fields'] or pending(view):
        raise StateStoreError('Evidence request target or pending-return boundary differs.')
    direction=active_direction(view)['direction_id']
    # Bind the field family and direction, not wording, hashes or request names.
    semantic_key=digest(dict(direction=direction,kind=ref.object_schema,field=value['target_field']))
    prior=[view.read_object(r) for _,r in view.references('research_requests')
           if view.read_object(r).get('budget_scope',{}).get('semantic_key')==semantic_key]
    dev = value['schema_version'] == SCHEMA_V2
    if not dev and (len(prior)>=3 or query_count(view,semantic_key)>=3 or no_progress_count(view,semantic_key)>=2):
        raise StateStoreError('This semantic information need exhausted its three request revisions.')
    if not dev and prior and any(r['budget_scope']['cost_limit_microusd'] != value['cost_limit_microusd'] for r in prior):
        raise StateStoreError('A semantic evidence allowance cannot be renewed by another request.')
    extra = {}
    if dev:
        from .evidence_need_context import binding, repeated
        extra = binding(view, ref, value['focused_issue_ids'])
        if repeated(view, extra):
            raise StateStoreError('This evidence action already consumed the same materials and scientific obligations.')
    elif _bounded_review_target(view, ref):
        extra = review_progress_scope(view, ref)
    return dict(question=value['question'],purpose=value['purpose'],completion_conditions=value['completion_conditions'],
        target_artifact_kind=ref.object_schema,target_artifact_sha256=ref.sha256,
        budget_scope=dict(schema_version=value['schema_version'],scope='request',direction_id=direction,
            semantic_key=semantic_key,cost_limit_microusd=value['cost_limit_microusd'],
            target_field=value['target_field'],return_node_id=selected['plan_node_id'],
            turn_id=turn['turn_id'],baseline_relation_pairs=coverage_pairs(view),
            baseline_evidence_sha256s=sorted(r.sha256 for _,r in view.references('evidence')), **extra))


def feedback(view):
    from .experiment_commitment import enabled
    from .condition_aware_proposal import composition_enabled
    if view.get('task','root') is None or not (enabled(view) or composition_enabled(view)):
        return []
    rows=[]
    for key,ref in view.references('research_requests'):
        request=view.read_object(ref)
        returned=view.get('research_request_parent_returns',key)
        if not modern(request) or returned is None:
            continue
        result=view.get('research_request_results',returned['result_ref'])
        target=view.reference('research_artifacts',request['target_artifact_sha256'])
        rows.append(dict(request=request,result=result,requested_material=view.read_object(target),
            return_consumer=request['budget_scope']['return_node_id'],
            interpretation='New materials and unresolved conditions require a scientific decision; request completion is not evidence sufficiency.'))
        if developing(request):
            from .evidence_need_context import materials
            returned_materials = {}
            sources = {ref.sha256:ref for collection in ('research_artifacts','evidence')
                       for _,ref in view.references(collection)}
            for sha in result['material_refs']:
                ref = sources.get(sha)
                if ref is None:
                    raise StateStoreError('Evidence feedback lost a returned scientific source.')
                for material in materials(view,ref):
                    returned_materials[material['ref']['sha256']] = material
            rows[-1]['returned_materials'] = [returned_materials[key] for key in sorted(returned_materials)]
    return sorted(rows,key=lambda row:row['request']['source_state_ref']['sequence'])


def query_count(view, semantic_key):
    from .execution_state import read_skill_executions
    from .task_control import research_request_for_lineage
    count=0
    for e in read_skill_executions(view):
        call=e['skill_invocation']
        if call['capability_id'] != 'literature.query.plan':
            continue
        request=research_request_for_lineage(view,call['plan_node_id'])
        if modern(request) and request['budget_scope']['semantic_key']==semantic_key:
            count+=1
    return count


def query_available(view):
    requests=pending(view)
    return not requests or all(developing(r) or query_count(view,r['budget_scope']['semantic_key'])<3 for r in requests)


def developing_pending(view):
    return any(developing(r) for r in pending(view))


def terminal_result(view, *, node_id, capability, result, output_refs=()):
    """Return only after reviewed evidence, a bounded empty plan or actual failure."""
    from .task_control import research_request_for_lineage
    request=research_request_for_lineage(view,node_id)
    if not modern(request) or view.reference('research_request_parent_returns',request['request_id']) is not None:
        return None
    outputs=result.get('outputs',{})
    if result['status']!='completed':
        return dict(status='recovery_exhausted',reason_code=result.get('reason_code') or 'request_failed',
                    material_refs=[],candidate_refs=[],evidence_refs=[])
    if capability=='literature.query.plan' and outputs.get('query_count')==0:
        return dict(status='no_suitable_material',reason_code='no_new_executable_query',
                    material_refs=[],candidate_refs=[],evidence_refs=[])
    if capability=='literature.fulltext.acquire' and outputs.get('acquired_count')==0:
        return dict(status='source_unavailable',reason_code='requested_fulltext_unavailable',
                    material_refs=[],candidate_refs=[],evidence_refs=[])
    reason = exhausted_materials(view,request,node_id,capability,result,output_refs=output_refs)
    if isinstance(reason,dict):
        return reason
    if reason is not None:
        return dict(status='no_suitable_material',reason_code=reason,
                    material_refs=[],candidate_refs=[],evidence_refs=[])
    if capability!='evidence.coverage.inspect':
        return None
    baseline=set(request['budget_scope']['baseline_evidence_sha256s'])
    added=sorted(ref.sha256 for _,ref in view.references('evidence') if ref.sha256 not in baseline)
    reason='reviewed_evidence_with_remaining_gaps' if outputs.get('open_gap_count') else 'reviewed_evidence_returned'
    from .research_workspace_v2 import ResearchArtifactReadView
    from .evidence_planning import _coverage_accepted_pairs
    coverage=ResearchArtifactReadView(view,staged_refs=output_refs).read_json(outputs['coverage_sha256'])
    if not (_coverage_accepted_pairs(coverage)-{tuple(row) for row in request['budget_scope']['baseline_relation_pairs']}):
        reason='coverage_without_new_accepted_relations'
    scope = request['budget_scope']
    if scope.get('review_progress_schema') == REVIEW_PROGRESS_SCHEMA:
        atoms = scope['review_target_atom_ids']
        if not atoms:
            reason = 'review_target_progress_unknown'
        elif set(review_source_facts(view, atoms)) - set(scope['baseline_review_source_facts']):
            reason = 'review_target_source_progress'
        else:
            reason = 'review_target_no_new_source_facts'
    if developing(request):
        from .evidence_need_context import returned_materials
        materials, candidates = returned_materials(view, request, output_refs)
        return dict(status='materials_available' if materials else 'no_suitable_material',
            reason_code='source_results_require_independent_review',
            material_refs=sorted(set(materials + added + [outputs['coverage_sha256']])),
            candidate_refs=candidates, evidence_refs=added)
    return dict(status='materials_available' if added else 'no_suitable_material',reason_code=reason,
        material_refs=added+[outputs['coverage_sha256']],candidate_refs=[],evidence_refs=added)


def allowance_at_call(store, record):
    from .store_v2 import StateRef
    requests=pending(store.view(StateRef.parse(record['prepared_state_ref'])))
    if len(requests)>1:
        raise StateStoreError('Only one unresolved Policy evidence request can own a call.')
    if not requests:
        return None
    request=requests[0]
    return dict(schema_version=request['budget_scope']['schema_version'],request_id=request['request_id'],request_sha256=digest(request),
        semantic_key=request['budget_scope']['semantic_key'],cost_limit_microusd=request['budget_scope']['cost_limit_microusd'])


def result_records(view, *, node_id, capability, result, output_refs=()):
    from .task_control import (research_request_for_lineage, build_research_request_result,
                               research_request_parent_return)
    terminal = terminal_result(view, node_id=node_id, capability=capability, result=result, output_refs=output_refs)
    if terminal is None:
        return {}
    request = {k:v for k,v in research_request_for_lineage(view,node_id).items() if k != 'request_sha256'}
    if developing(request):
        from .evidence_need_context import returned_materials
        materials,candidates = returned_materials(view,request,output_refs)
        terminal['material_refs'] = sorted(set(terminal['material_refs']) | set(materials))
        terminal['candidate_refs'] = sorted(set(terminal['candidate_refs']) | set(candidates))
    record = build_research_request_result(request=request, source_state_ref=view.state_ref.as_dict(),
        created_at=result['created_at'], **terminal)
    return {('research_request_results',record['result_id']):record,
            ('research_request_parent_returns',request['request_id']):research_request_parent_return(request,record)}


def validate_result_transition(view, batch):
    from .execution_state import validate_execution_record
    from .store_v2 import ObjectRef
    from .task_control import research_request_for_lineage
    from .turn_state import pending_turn
    request_updates = [u for u in batch.updates if u.collection in {'research_requests','research_request_bindings'}]
    guarded = [u for u in request_updates if modern(view.read_object(u.value))
               or modern(view.get(u.collection,u.key))]
    if guarded:
        turn = pending_turn(view)
        if (turn is None or not turn['selected_action'].get('evidence_need_schema')
                or turn['selected_action']['action_type']!='research_request'
                or not any(u.collection=='run_control' for u in batch.updates)
                or len(request_updates)!=2 or len(guarded)!=2
                or any(view.reference(u.collection,u.key) is not None for u in guarded)):
            raise StateStoreError('Policy evidence requests require their atomic creation control and cannot be overwritten.')
    expected = {}
    modern_execution = False
    for update in batch.updates:
        if update.collection != 'executions':
            continue
        execution = validate_execution_record(view.read_object(update.value))
        call = view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']
        if modern(research_request_for_lineage(view,call['plan_node_id'])):
            modern_execution = True
            expected.update(result_records(view,node_id=call['plan_node_id'],capability=call['capability_id'],
                                           result=execution['skill_result'],output_refs=batch.audit_refs))
    actual = {}
    for update in batch.updates:
        if update.collection not in {'research_request_results','research_request_parent_returns'}:
            continue
        value = view.read_object(update.value)
        request = view.get('research_requests',value['request_id'])
        key_request = (view.get('research_requests',update.key)
                       if update.collection=='research_request_parent_returns' else None)
        prior = view.get(update.collection,update.key)
        prior_request = None if prior is None else view.get('research_requests',prior['request_id'])
        if modern(request) or modern(key_request) or modern(prior_request):
            expected_key = value['request_id'] if update.collection=='research_request_parent_returns' else value['result_id']
            if update.key != expected_key or request is None:
                raise StateStoreError('Policy evidence return key differs from its bound request.')
            key = (update.collection,update.key)
            if key in actual or view.reference(*key) is not None:
                raise StateStoreError('Policy evidence returns are immutable and paired.')
            actual[key] = value
        elif modern_execution:
            raise StateStoreError('Policy evidence execution returned an unrelated request.')
    if actual != expected:
        raise StateStoreError('Policy evidence return differs from its atomic terminal execution.')


def available_fields(view, ref, *, schema=None):
    from .task_control import active_direction
    schema = schema or (SCHEMA_V2 if development_enabled(view) else SCHEMA)
    if schema == SCHEMA_V2:
        from .evidence_need_context import binding, repeated
        from .evidence_need_context import open_issues
        issue_ids = [i['issue_id'] for i in open_issues(view.read_object(ref),view=view)]
        return [] if repeated(view, binding(view, ref, issue_ids)) else fields_for(view.read_object(ref))
    direction = active_direction(view)['direction_id']
    prior = [view.read_object(r) for _,r in view.references('research_requests')]
    result = []
    fields = ['issues'] if _bounded_review_target(view, ref) else fields_for(view.read_object(ref))
    for field in fields:
        key = digest(dict(direction=direction,kind=ref.object_schema,field=field))
        if (sum(r.get('budget_scope',{}).get('semantic_key')==key for r in prior)<3
                and query_count(view,key)<3 and no_progress_count(view,key)<2):
            result.append(field)
    return result


def _bounded_review_target(view, ref):
    from .condition_aware_proposal import composition_enabled
    from .proposal_contracts import PROPOSAL_ISSUE_LEDGER_SCHEMA
    from .proposal_rubrics_review import LEDGER
    return (ref.object_schema in {PROPOSAL_ISSUE_LEDGER_SCHEMA, LEDGER}
            and composition_enabled(view))


def review_progress_scope(view, ref):
    """Derive scope from the immutable Review sources, never Policy's wording."""
    from .proposal_contracts import validate_proposal_issue_ledger, validate_proposal_evidence_view
    ledger = validate_proposal_issue_ledger(view.read_object(ref))
    candidate = view.get('research_artifacts', ledger['candidate_sha256'])
    if candidate is None:
        raise StateStoreError('Review evidence request lost its source candidate.')
    evidence = view.get('research_artifacts', candidate['evidence_view_sha256'])
    if evidence is None:
        raise StateStoreError('Review evidence request lost its source EvidenceView.')
    evidence = validate_proposal_evidence_view(evidence)
    ids = {eid for issue in ledger['issues']
           if issue['status']=='open' and issue['required_action']=='request_evidence'
           for eid in issue['evidence_ids']}
    atoms = sorted({row['target_atom_id'] for row in evidence['evidence'] if row['evidence_id'] in ids})
    return dict(review_progress_schema=REVIEW_PROGRESS_SCHEMA, review_target_atom_ids=atoms,
                baseline_review_source_facts=review_source_facts(view, atoms))


def review_source_facts(view, atom_ids):
    """Accepted source observations for the bound atoms, excluding receipts/prose."""
    if not atom_ids:
        return []
    from .evidence_state import read_evidence
    from .store_v2 import ObjectRef
    facts = set()
    for evidence in read_evidence(view):
        if evidence['target_atom_id'] not in atom_ids:
            continue
        statement = view.read_object(ObjectRef.parse(evidence['bindings']['statement']))
        relation = view.read_object(ObjectRef.parse(evidence['artifact']))
        facts.add(digest(dict(target_atom_id=evidence['target_atom_id'], relation=relation['relation'],
            source={k:statement[k] for k in ('document_text_sha256','char_start','char_end','quote_sha256')})))
    return sorted(facts)


def exhausted_materials(view,request,node_id,capability,result,*,output_refs=()):
    from .execution_state import read_skill_executions
    calls = [view.read_object(ref)['invocation'] for _,ref in view.references('skill_invocations')
             if view.read_object(ref)['invocation']['plan_node_id']==node_id]
    if not calls:
        return None
    call = max(calls,key=lambda c:c['source_state_ref']['sequence'])
    history = read_skill_executions(view)
    if capability=='literature.shortlist.verify':
        if result['outputs'].get('readable_count',result['outputs'].get('accepted_count',0))==0:
            return 'no_readable_source_after_review'
        review = view.read_object(view.reference('research_artifacts',call['inputs']['review_sha256']))
        selected = {r['candidate_id'] for r in review['items'] if r['verdict'] in {'accepted','support_only'}}
        acquired, reviewed = set(), set()
        for e in history:
            if e['skill_invocation']['capability_id']!='literature.fulltext.acquire' or e['skill_result']['status']!='completed':
                continue
            index = view.read_object(view.reference('research_artifacts',e['skill_result']['outputs']['fulltext_index_sha256']))
            for sha in index['items']:
                receipt=view.read_object(view.reference('research_artifacts',sha))
                if receipt['status']=='acquired':
                    acquired.add(receipt['candidate_id'])
        for e in history:
            if e['skill_invocation']['capability_id']!='literature.atom.review' or e['skill_result']['status']!='completed':
                continue
            atom_review=view.read_object(view.reference('research_artifacts',e['skill_result']['outputs']['atom_review_sha256']))
            atoms=view.read_object(view.reference('research_artifacts',atom_review['atom_set_sha256']))['atoms']
            accepted={i['atom_id'] for i in atom_review['items'] if i['verdict']=='accepted'}
            reviewed.update(a['candidate_id'] for a in atoms if a['atom_id'] in accepted)
        if selected and selected<=acquired and selected<=reviewed:
            return 'retrieval_added_no_new_readable_source'
    if capability=='literature.search' and (developing(request) or query_count(view,request['budget_scope']['semantic_key'])>=3):
        from .task_control import research_request_for_lineage
        sha = call['inputs']['query_plan_sha256']
        plan = view.read_object(view.reference('research_artifacts',sha))
        searches = {e['skill_invocation']['inputs']['query_index']:e['skill_result'] for e in history
            if e['skill_invocation']['capability_id']=='literature.search'
            and e['skill_invocation']['inputs']['query_plan_sha256']==sha
            and (owner:=research_request_for_lineage(view,e['skill_invocation']['plan_node_id'])) is not None
            and owner['request_id']==request['request_id']}
        searches[call['inputs']['query_index']]=result
        if (set(searches)==set(range(len(plan['queries'])))
                and all(r['status']=='completed' and r['outputs'].get('candidate_count')==0 for r in searches.values())):
            from .research_workspace_v2 import ResearchArtifactReadView
            workspace=ResearchArtifactReadView(view,staged_refs=output_refs)
            receipts=sorted({r['outputs']['search_receipt_sha256'] for r in searches.values()})
            def genuine_zero(sha):
                receipt=workspace.read_json(sha)
                return receipt['status']!='inconclusive_provider' and any(
                    p['status'] in {'completed','ok','zero_results'} for p in receipt['provider_attempts'])
            zero=all(genuine_zero(ref) for ref in receipts)
            return dict(status='no_suitable_material' if zero else 'source_unavailable',
                reason_code=(('completed_queries_without_candidates' if zero else 'completed_queries_provider_unavailable')
                    if developing(request) else ('semantic_query_limit_without_candidates' if zero else 'semantic_query_limit_provider_unavailable')),
                material_refs=receipts,candidate_refs=[],evidence_refs=[])
    return None


def query_at_call(store, record):
    from .store_v2 import ObjectRef, StateRef
    view=store.view(StateRef.parse(record['prepared_state_ref']))
    if not pending(view):
        return None
    # The request is committed after prepared_state_ref. Keep scientific lookup
    # at that fixed state, but read the exact journal-bound request from storage.
    request=store.read_object(ObjectRef.parse(record['request_ref']))
    matches=[view.read_object(ref)['invocation'] for _,ref in view.references('skill_invocations')
             if request['operation_id'].startswith(view.read_object(ref)['invocation']['invocation_id']+':model:')]
    if len(matches)>1:
        raise StateStoreError('Model call has ambiguous query invocation identity.')
    if matches and matches[0]['capability_id']=='literature.query.plan':
        return matches[0]['invocation_id']
    return None


def coverage_pairs(view):
    from .execution_state import read_skill_executions
    from .evidence_planning import _coverage_accepted_pairs
    pairs=set()
    for e in read_skill_executions(view):
        if e['skill_invocation']['capability_id']=='evidence.coverage.inspect' and e['skill_result']['status']=='completed':
            coverage=view.read_object(view.reference('research_artifacts',e['skill_result']['outputs']['coverage_sha256']))
            pairs.update(_coverage_accepted_pairs(coverage))
    return [list(pair) for pair in sorted(pairs)]


def no_progress_count(view,semantic_key):
    requests=[view.read_object(ref) for _,ref in view.references('research_requests')
              if view.read_object(ref).get('budget_scope',{}).get('semantic_key')==semantic_key]
    count=0
    for request in sorted(requests,key=lambda r:r['source_state_ref']['sequence']):
        returned=view.get('research_request_parent_returns',request['request_id'])
        if returned is None:
            continue
        result=view.get('research_request_results',returned['result_ref'])
        if result['reason_code'] in {'coverage_without_new_accepted_relations',
                'review_target_progress_unknown','review_target_no_new_source_facts'}:
            count+=1
        elif result['reason_code'] in {'reviewed_evidence_with_remaining_gaps','reviewed_evidence_returned',
                'review_target_source_progress'}:
            count=0
    return count


def reading_choices(context, options, recovery):
    """Bind reusable parsed sources to the current request without downloading again."""
    from .discovery_planning import selected_node
    from .research_capability_routing import outputs_by_node
    from .research_evidence_skills import (FULLTEXT_ACQUIRE_CAPABILITY, PASSAGE_RANK_CAPABILITY,
        PDF_PARSE_CAPABILITY, SHORTLIST_VERIFY_CAPABILITY)
    from .reading_selection import reading_ids
    from .contracts import canonical_json_bytes
    choices=[a for a in options if a['capability_id']==FULLTEXT_ACQUIRE_CAPABILITY
        and set(selected_node(a)['dependencies']) & recovery]
    if not pending(context.store.view):
        return choices
    outputs=outputs_by_node(context.store)
    nodes={n['node_id']:n for n in context.plan['nodes']}
    current=[n for n in nodes.values() if n['state']=='verified' and n['node_id'] in recovery
        and n['capability_id']==SHORTLIST_VERIFY_CAPABILITY]
    for shortlist_node in current:
        sha=outputs[shortlist_node['node_id']]['shortlist_sha256']
        selected=set(reading_ids(context.workspace.read_json(sha)))
        for option in options:
            if option['capability_id']!=PASSAGE_RANK_CAPABILITY:
                continue
            node=selected_node(option)
            parsed=[key for key in node['dependencies'] if nodes[key]['capability_id']==PDF_PARSE_CAPABILITY]
            if len(parsed)!=1:
                continue
            index=context.workspace.read_json(outputs[parsed[0]]['parsed_index_sha256'])
            papers=[context.workspace.read_json(sha) for sha in index['items']]
            parsed_papers=[p for p in papers if p['status']=='parsed']
            if not any(p['candidate_id'] in selected for p in parsed_papers):
                continue
            from .atomization_planning import selected_materials, section_id
            sections=set(selected_materials(option))
            if sections:
                allowed_sections={section_id(p['chunk_index_sha256'],chunk['section'])
                    for p in parsed_papers if p['candidate_id'] in selected
                    for chunk in context.workspace.read_json(p['chunk_index_sha256'])['chunks']}
                if not sections<=allowed_sections:
                    continue
            elif any(p['candidate_id'] not in selected for p in parsed_papers):
                # Mixed saved indexes remain reusable through explicit sections
                # of the currently requested papers, never a whole-index selection.
                continue
            node=dict(node,dependencies=sorted(set(node['dependencies'])|{shortlist_node['node_id']}))
            before,rest=option['description'].split('\n<node>\n',1)
            _,after=rest.split('\n</node>',1)
            choices.append(dict(option,description=before+' The source is already parsed; use it for the current information need.'
                +'\n<node>\n'+canonical_json_bytes(node).decode().strip()+'\n</node>'+after))
    return choices
