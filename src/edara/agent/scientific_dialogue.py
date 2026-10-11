"""Prospective, source-bound scientific dialogue; no scientific values are inferred."""
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError, CommitBatch, StateUpdate, digest
from .resources import exact, string
from .skill_contracts import build_skill_spec

AUTH = 'edara.scientific-dialogue-authorization/v1'
INPUT = 'edara.scientific-dialogue-input/v1'
RECORD = 'edara.scientific-dialogue-record/v1'
CONTEXT = 'edara.scientific-dialogue-context/v1'
INPUT_V2 = 'edara.scientific-dialogue-input/v2'
RECORD_V2 = 'edara.scientific-dialogue-record/v2'
CONTEXT_V2 = 'edara.scientific-dialogue-context/v2'
CAPABILITIES = ('science.respond', 'science.clarify', 'science.adjudicate')
MAX_ROUNDS = 3


def specs(*, rubrics=False):
    return [build_skill_spec(skill_id='skill.'+cap,skill_version='v2' if rubrics else 'v1',capability_id=cap,
        input_schema={'input_sha256':'sha256','definition_sha256':'sha256'},
        output_schema={'record_sha256':'sha256','passed':'boolean'},
        required_permissions=['filesystem_read','filesystem_write','model_calls'],
        evidence_requirement='independent_evaluator',failure_classes=['gate_rejected','harness_failure','plan_error','budget_exhausted'],
        idempotency='content_hash',compensation_action=None) for cap in CAPABILITIES]


def enabled(view):
    root=view.get('task','root') or {}
    return (view.get('scientific_dialogue_authorization','current') is not None
        or set(CAPABILITIES)<=set(root.get('allowed_capabilities',[])))


def validate_authorization(value):
    exact(value,{'schema_version','source_state_ref','authorization','created_at','skill_specs','max_rounds'},'scientific dialogue authorization')
    if value['schema_version']!=AUTH or value['skill_specs']!=specs() or value['max_rounds']!=MAX_ROUNDS:
        raise StateStoreError('Scientific dialogue authorization differs from the finite capability pack.')
    StateRef.parse(value['source_state_ref']);string(value['authorization'],'authorization')
    from .contracts import _created_at
    _created_at(value['created_at'],'authorization time')
    return value


CODEC=ObjectCodec('scientific_dialogue_authorization',AUTH,validate_authorization,'artifact_json')


def activate(store,*,expected,authorization,created_at):
    view=store.view()
    from .preparation_revision import _safe_model_boundary
    from .turn_state import pending_turn
    if (view.state_ref!=expected or enabled(view)
        or (view.get('run_control','current') or {}).get('status')!='paused'
        or pending_turn(view) is not None):
        raise StateStoreError('Dialogue activation requires a settled prospective pause.')
    _safe_model_boundary(view)
    root=view.get('task','root')
    if any(not root['permission_ceiling'].get(p) for s in specs() for p in s['required_permissions']):
        raise StateStoreError('Dialogue activation cannot expand permissions.')
    value=validate_authorization(dict(schema_version=AUTH,source_state_ref=expected.as_dict(),
        authorization=authorization,created_at=created_at,skill_specs=specs(),max_rounds=MAX_ROUNDS))
    ref=store.put_object('scientific_dialogue_authorization',value)
    batch=CommitBatch((StateUpdate('scientific_dialogue_authorization','current',ref),),audit_refs=(ref,),reason='scientific_dialogue_enabled')
    store.commit(expected,batch)
    return ref


def validate_authority_transition(view,batch):
    entries=[u for u in batch.updates if u.collection=='scientific_dialogue_authorization']
    for update in entries:
        from .preparation_revision import _safe_model_boundary
        from .turn_state import pending_turn
        value=validate_authorization(view.read_object(update.value))
        if (len(batch.updates)!=1 or update.key!='current' or enabled(view)
            or StateRef.parse(value['source_state_ref'])!=view.state_ref
            or (view.get('run_control','current') or {}).get('status')!='paused' or pending_turn(view) is not None):
            raise StateStoreError('Dialogue activation requires a settled prospective pause.')
        _safe_model_boundary(view)
        root=view.get('task','root')
        if any(not root['permission_ceiling'].get(p) for s in specs() for p in s['required_permissions']):
            raise StateStoreError('Dialogue activation cannot expand permissions.')


def issue_id(issue):
    # Material hashes and prose cannot create a fresh allowance for the same dispute.
    return 'science-issue-'+digest({k:issue[k] for k in ('code','owner','source','path')})


def chain_key(sources,issues):
    return digest(dict(goal=sources['goal'],issues=sorted({issue_id(i) for i in issues})))


def validate_input(value):
    exact(value,{'schema_version','scientific_input_ref','definition_ref','review_ref','history',
        'chain_key','round_index','mode','reopens'},'scientific dialogue input')
    if value['schema_version'] not in {INPUT, INPUT_V2} or value['mode'] not in CAPABILITIES:
        raise StateStoreError('Unknown scientific dialogue mode.')
    for key in ('scientific_input_ref','definition_ref','review_ref'):ObjectRef.parse(value[key])
    if value['reopens'] is not None:
        exact(value['reopens'],{'adjudication_ref','before','after'},'scientific reopening')
        ObjectRef.parse(value['reopens']['adjudication_ref'])
        from .preparation import sha
        for key in ('before','after'):sha(value['reopens'][key],key)
        if value['reopens']['before']==value['reopens']['after']:
            raise StateStoreError('Reopening requires changed scientific facts or method.')
    if not isinstance(value['history'],list):raise StateStoreError('Dialogue history must be explicit.')
    for ref in value['history']:ObjectRef.parse(ref)
    if len(value['chain_key'])!=64 or type(value['round_index']) is not int or not 1<=value['round_index']<=MAX_ROUNDS:
        raise StateStoreError('Dialogue identity or round bound differs.')
    return value


def citations(rows,sources):
    from .scientific_definition import pointer
    if not isinstance(rows,list) or not rows:raise StateStoreError('Scientific response requires source citations.')
    for row in rows:
        exact(row,{'source','path'},'dialogue citation')
        if row['source'] not in sources:raise StateStoreError('Dialogue citation names an absent source.')
        if row['path']!='/':pointer(sources[row['source']],row['path'])


def validate_record(value):
    base={'schema_version','input_sha256','model_receipt_sha256','capability','payload'}
    newer = isinstance(value, dict) and value.get('schema_version') == RECORD_V2
    assessed = newer and value.get('capability') != 'science.respond'
    if assessed:
        base.add('assessment')
    exact(value,base,'scientific dialogue record')
    if value['schema_version'] not in {RECORD, RECORD_V2} or value['capability'] not in CAPABILITIES:
        raise StateStoreError('Unknown scientific dialogue record.')
    from .preparation import sha
    for key in ('input_sha256','model_receipt_sha256'):sha(value[key],key)
    if not isinstance(value['payload'],dict):raise StateStoreError('Dialogue requires its exact formal model answer.')
    if assessed:
        from .proposal_rubrics import validate_assessment
        assessment = validate_assessment(value['assessment'])
        if (assessment['model_receipt_sha256'] != value['model_receipt_sha256']
                or assessment['ratings'] != value['payload'].get('ratings')):
            raise StateStoreError('Dialogue ratings changed their actual reviewer answer.')
    return value


def validate_payload(cap,payload,sources,definition,issues,*,rubrics=False):
    from .scientific_definition import check_issue_paths,texts
    known={issue_id(i) for i in issues}
    if cap=='science.respond':
        exact(payload,{'responses'},'scientific author response')
        responses=payload['responses']
        if not isinstance(responses,list) or any(not isinstance(r,dict) for r in responses) or {r.get('issue_id') for r in responses}!=known or len(responses)!=len(known):
            raise StateStoreError('Author must address every original issue exactly once.')
        for row in responses:
            exact(row,{'issue_id','action','reason','citations'},'scientific issue response')
            if row['action'] not in {'clarify','disagree','revise','missing_evidence','missing_capability'}:
                raise StateStoreError('Unknown scientific response action.')
            string(row['reason'],'response reason');citations(row['citations'],sources)
        return payload
    fields={'outcome','issues','rationale','answers','limitations','allowed_claims','no_progress'}
    if rubrics:
        fields.add('ratings')
    exact(payload,fields,'scientific reviewer dialogue')
    if rubrics:
        from .proposal_rubrics import validate_ratings
        from .scientific_definition import validate_issue
        validate_ratings(payload['ratings'])
        if not isinstance(payload['issues'], list):
            raise StateStoreError('Scientific reviewer issues must be a list.')
        for row in payload['issues']:
            validate_issue(row, rubrics=True)
    outcomes=({'continue','scientific_revision','missing_evidence','missing_capability','budget_insufficient','ready_for_adjudication'}
        if cap=='science.clarify' else {'pass','accept_limited','scientific_revision','missing_evidence','missing_capability','budget_insufficient','reject'})
    if payload['outcome'] not in outcomes or type(payload['no_progress']) is not bool:
        raise StateStoreError('Unknown scientific reviewer disposition.')
    string(payload['rationale'],'review rationale');check_issue_paths(payload['issues'],sources)
    if not isinstance(payload['answers'],list) or any(not isinstance(r,dict) for r in payload['answers']) or {r.get('issue_id') for r in payload['answers']}!=known or len(payload['answers'])!=len(known):
        raise StateStoreError('Reviewer must locate and answer every disputed issue exactly once.')
    for row in payload['answers']:
        exact(row,{'issue_id','answer','citations','minimum_resolution'},'scientific clarification')
        string(row['answer'],'answer');string(row['minimum_resolution'],'minimum resolution');citations(row['citations'],sources)
    texts(payload['allowed_claims'],'allowed claims')
    if not set(payload['allowed_claims'])<=set(definition['allowed_claims']):
        raise StateStoreError('Reviewer cannot add claims or silently change the author definition.')
    if not isinstance(payload['limitations'],list):raise StateStoreError('Scientific limitations must be explicit.')
    for row in payload['limitations']:
        exact(row,{'issue_id','statement','citations'},'scientific limitation')
        if row['issue_id'] is not None and row['issue_id'] not in known:raise StateStoreError('Limitation points to an unknown issue.')
        string(row['statement'],'limitation');citations(row['citations'],sources)
    if payload['outcome'] in {'pass','accept_limited'}:
        if payload['issues'] or payload['allowed_claims']!=definition['allowed_claims']:
            raise StateStoreError('Approval requires no blockers and the exact author-approved claim scope; scope changes return to author.')
        if payload['outcome']=='accept_limited' and not payload['limitations']:
            raise StateStoreError('Limited acceptance requires sourced limitations.')
    elif payload['outcome'] not in {'continue','ready_for_adjudication'} and not payload['issues']:
        raise StateStoreError('Nonapproval must preserve its concrete blocking findings.')
    required_owner={'missing_evidence':'evidence','missing_capability':'engineering','budget_insufficient':'budget'}.get(payload['outcome'])
    if required_owner and not any(i['owner']==required_owner for i in payload['issues']):
        raise StateStoreError('Scientific resource disposition lacks its matching responsibility.')
    return payload


VALIDATORS={INPUT:validate_input,INPUT_V2:validate_input,RECORD:validate_record,RECORD_V2:validate_record}


def history(view):
    from .execution_state import read_skill_executions
    result=[]
    for row in read_skill_executions(view):
        call,done=row['skill_invocation'],row['skill_result']
        if call['capability_id'] not in CAPABILITIES or done['status']!='completed':continue
        ref=view.reference('research_artifacts',done['outputs']['record_sha256'])
        record=validate_record(view.read_object(ref))
        data=validate_input(view.get('research_artifacts',call['inputs']['input_sha256']))
        result.append((ref,record,data,call))
    return result


def science_signature(view,sources,definition):
    from .scientific_action_progress import scientific_material
    values={key:scientific_material(view.read_object(ObjectRef.parse(ref))) for key,ref in sources.items()}
    for key in ('hypothesis','method'):
        material=values.get(key)
        if isinstance(material,dict):
            for wrapper in ('parent_candidate_id','revision','trigger_reason','status','plan_id','derivation'):
                material.pop(wrapper,None)
    formal={key:value for key,value in definition.items() if key not in {
        'schema_version','input_sha256','model_receipt_sha256','experiment_commitment'}}
    return digest(dict(sources=values,definition=formal))


def related_history(view,sources,issues):
    """Keep the allowance of each unchanged dispute when other findings change."""
    current_ids={issue_id(i) for i in issues}
    rows=[]
    for row in history(view):
        data=row[2]
        basis=view.read_object(ObjectRef.parse(data['scientific_input_ref']))
        if basis['sources']['goal']!=sources['goal']:continue
        review=view.read_object(ObjectRef.parse(data['review_ref']))
        rows.append((row,{issue_id(i) for i in review['issues']}))
    related=set(current_ids)
    while True:
        expanded=related | {key for _,ids in rows if ids & related for key in ids}
        if expanded==related:break
        related=expanded
    chain=[row for row,ids in rows if ids & related]
    counts={key:sum(row[1]['capability']=='science.respond' for row,ids in rows if key in ids)
        for key in current_ids}
    return chain,max(counts.values(),default=0)


def current(view,sources,definition=None,review=None):
    if not enabled(view):return None
    if definition is None or review is None:
        from .scientific_feasibility import records
        found=records(view,sources)
        if 'science.define' not in found:return None
        definition=found['science.define'][0]
        review=found['science.review'][0] if 'science.review' in found else None
    from .preparation import artifact_sha256
    # An unchanged terminal cannot be evaded by a fresh review with empty or
    # re-labelled findings. Check the complete goal history before issue routing.
    terminals=[]
    signature=science_signature(view,sources,definition)
    for row in history(view):
        if row[1]['capability']!='science.adjudicate':continue
        original=view.read_object(ObjectRef.parse(row[2]['scientific_input_ref']))
        if original['sources']['goal']!=sources['goal']:continue
        prior_definition=view.read_object(ObjectRef.parse(row[2]['definition_ref']))
        terminals.append((row,science_signature(view,original['sources'],prior_definition)))
    matching=next((row for row,old in reversed(terminals) if old==signature),None)
    if review is None:
        if matching is None:return None
        review=view.read_object(ObjectRef.parse(matching[2]['review_ref']))
    if not review['issues'] and matching is None:return None
    key=chain_key(sources,review['issues'])
    chain,rounds=related_history(view,sources,review['issues'])
    active=[r for r in chain if r[2]['definition_ref']['sha256']==artifact_sha256(definition)
        and r[2]['review_ref']['sha256']==artifact_sha256(review)]
    last=active[-1] if active else None
    terminal=next((r for r in reversed(active) if r[1]['capability']=='science.adjudicate'),None)
    if terminal is None and matching is not None:
        terminal=matching;last=matching
    previous=next((r for r in reversed(chain) if r[1]['capability']=='science.adjudicate'),
        terminals[-1][0] if terminals else None)
    reopens=None
    if terminal is None and previous is not None:
        prior_input=view.read_object(ObjectRef.parse(previous[2]['scientific_input_ref']))
        prior_definition=view.read_object(ObjectRef.parse(previous[2]['definition_ref']))
        before=science_signature(view,prior_input['sources'],prior_definition)
        after=science_signature(view,sources,definition)
        if before==after:
            terminal=previous
            if last is None:last=previous
        else:reopens=dict(adjudication_ref=previous[0].as_dict(),before=before,after=after)
    return dict(chain_key=key,chain=chain,active=active,rounds=rounds,last=last,terminal=terminal,
        definition=definition,review=review,sources=sources,reopens=reopens)


def round_index(state,capability):
    return min(MAX_ROUNDS,state['rounds']+1 if capability=='science.respond' else max(1,state['rounds']))


def next_capability(state):
    if state is None or state['terminal'] is not None:return None
    last=state['last']
    if last is None:return 'science.adjudicate' if state['rounds']>=MAX_ROUNDS else 'science.respond'
    cap,payload=last[1]['capability'],last[1]['payload']
    if cap=='science.respond':
        if any(r['action'] in {'revise','missing_evidence','missing_capability'} for r in payload['responses']):return None
        return 'science.clarify'
    if cap=='science.clarify':
        if payload['no_progress'] or repeated_response(state) or state['rounds']>=MAX_ROUNDS or payload['outcome']=='ready_for_adjudication':return 'science.adjudicate'
        if payload['outcome']=='continue':return 'science.respond'
    return None


def repeated_response(state):
    rows=[r[1]['payload'] for r in state.get('chain',[]) if r[1]['capability']=='science.respond']
    return len(rows)>=2 and rows[-1]==rows[-2]


def revision_ready(state):
    if state is None:return True
    last=state['last']
    if last is None:return False
    payload=last[1]['payload']
    return (any(r['action']=='revise' for r in payload['responses']) if last[1]['capability']=='science.respond'
        else payload['outcome']=='scientific_revision')


def approval(view,sources):
    state=current(view,sources)
    if state is None or state['terminal'] is None:return None
    payload=state['terminal'][1]['payload']
    return state['terminal'][1] if payload['outcome'] in {'pass','accept_limited'} else None


def available(view,sources,definition,review,data,dependency):
    state=current(view,sources,definition,review)
    cap=next_capability(state)
    if cap is None:return None
    from .policy_evidence_need import pending
    if pending(view):return None
    from .preparation import artifact_sha256
    from .scientific_definition import INPUT_V2 as SCIENTIFIC_INPUT_V2
    body=validate_input(dict(schema_version=INPUT_V2 if data['schema_version']==SCIENTIFIC_INPUT_V2 else INPUT,
        scientific_input_ref=view.reference('research_artifacts',artifact_sha256(data)).as_dict(),
        definition_ref=view.reference('research_artifacts',artifact_sha256(definition)).as_dict(),
        review_ref=view.reference('research_artifacts',artifact_sha256(review)).as_dict(),
        history=[r[0].as_dict() for r in state['chain']],chain_key=state['chain_key'],
        round_index=round_index(state,cap),mode=cap,reopens=state['reopens']))
    key=digest(body)
    return dict(node_id='node-science-'+key,key=key,capability_id=cap,input=body,
        definition_sha256=artifact_sha256(definition),dependencies=[state['last'][3]['plan_node_id'] if state['last'] else dependency])


def frozen_context(view,data):
    data=validate_input(data)
    basis=view.read_object(ObjectRef.parse(data['scientific_input_ref']))
    definition=view.read_object(ObjectRef.parse(data['definition_ref']))
    review=view.read_object(ObjectRef.parse(data['review_ref']))
    sources={k:view.read_object(ObjectRef.parse(r)) for k,r in basis['sources'].items()}
    sources['definition']=definition
    records=[view.read_object(ObjectRef.parse(r)) for r in data['history']]
    from .scientific_definition import pointer
    issues=[dict(issue_id=issue_id(i),**i,quoted_value=(sources[i['source']] if i['path']=='/' else pointer(sources[i['source']],i['path']))) for i in review['issues']]
    return basis,definition,review,sources,records,issues


def final_review_context(view,invocation_id):
    if not enabled(view):return None
    prepared=view.get('skill_invocations',invocation_id)
    if prepared is None:return None
    call=prepared['invocation'];source=view.at(StateRef.parse(call['source_state_ref']))
    if not enabled(source):return None
    from .proposal_final_adjudication import dialogue_state
    context=dialogue_state(source,call['inputs'])
    from .research_workspace_v2 import ResearchArtifactReadView
    from .scientific_dialogue_skills import _context
    read=ResearchArtifactReadView(source).read_json
    early=[]
    for ref,record,data,_ in history(source):
        if record['capability']!='science.adjudicate':continue
        basis,definition,review,sources,exchanges,issues=_context(read,data)
        early.append(dict(ref=ref.as_dict(),record=record,input=data,scientific_input=basis,
            definition=definition,initial_review=review,original_sources=sources,exchanges=exchanges,issues=issues))
    from .proposal_rubrics import effective, stage_view
    config = effective(source)
    extra = {} if config is None else {'proposal_rubrics': stage_view(config, 'review')}
    return dict(context,schema_version=CONTEXT_V2 if config is not None else CONTEXT,
        max_rounds=MAX_ROUNDS,early_adjudications=early,**extra)


def stop_findings(view):
    if not enabled(view):return []
    from .preparation_resources import active_designs
    from .scientific_feasibility import sources_for
    result=[]
    for ref,_,method in active_designs(view):
        if not method['schema_version'].startswith('edara.method-design/'):continue
        state=current(view,sources_for(view,ref))
        if state is None or state['last'] is None or next_capability(state) is not None or revision_ready(state):continue
        from .scientific_dialogue_evidence import return_ready
        if return_ready(view,state):continue
        row=state['last'][1];payload=row['payload']
        if row['capability']=='science.respond':
            kinds={r['action'] for r in payload['responses']}
            outcome='missing_capability' if 'missing_capability' in kinds else 'missing_evidence'
        else:outcome=payload['outcome']
        if outcome in {'pass','accept_limited'}:continue
        result.append(dict(outcome=outcome,record_ref=state['last'][0].as_dict(),issues=state['review']['issues']))
    return result
