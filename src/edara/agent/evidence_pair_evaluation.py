"""Frozen, blind evidence-pair comparison; no result enters scientific Gate state."""
from __future__ import annotations

import json
from pathlib import Path
from .store_v2 import StateRef, ObjectRef, StateStoreError, digest
from .evidence_pair_ranking import build_plan, lexical_order, select
from .decisions import SERVICE, service_config, plan_reservation

PROTOCOL = 'edara.evidence-pair-shadow-protocol/v1'


def config(view):
    from .task_state import read_task_root
    return json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))


def capture_protocol(view):
    from .execution_state import read_skill_executions
    from .research_workspace_v2 import ResearchArtifactReadView
    from .evidence_scope import model_evidence_scope
    workspace = ResearchArtifactReadView(view)
    executions = [e for e in read_skill_executions(view)
        if e['skill_invocation']['capability_id'] == 'evidence.relation.review'
        and e['skill_result']['status'] == 'completed']
    if not executions:
        raise StateStoreError('Comparison requires completed independent relation judgments.')
    latest = max(executions, key=lambda e: view.version_sequence('executions', e['skill_invocation']['invocation_id']))
    contexts, labels = [], {}
    for execution in executions:
        call, result = execution['skill_invocation'], execution['skill_result']
        inputs = call['inputs']
        relations = [workspace.read_json(x) for x in workspace.read_json(result['outputs']['relation_index_sha256'])['items']]
        needs = {(x['target_atom_id'], x['requested_need']) for x in relations if x['status'] == 'accepted'}
        plan, atoms = workspace.read_json(inputs['evidence_plan_sha256']), workspace.read_json(inputs['atom_set_sha256'])
        gap = inputs.get('evidence_gap_sha256', '0' * 64)
        plan, atoms = model_evidence_scope(plan, atoms, None if gap == '0' * 64 else workspace.read_json(gap))
        statements = [dict(workspace.read_json(x), artifact_sha256=x)
            for x in workspace.read_json(inputs['statement_index_sha256'])['items']]
        for need in plan['needs']:
            if execution is not latest and (need['atom_id'], need['need']) not in needs:
                continue
            atom = next(x for x in atoms['atoms'] if x['atom_id'] == need['atom_id'])
            context = dict(source_invocation_id=call['invocation_id'], source_inputs=inputs,
                atom=atom, need=need, statements=statements)
            context['context_id'] = digest(context)
            contexts.append(context)
            labels[context['context_id']] = [x for x in relations
                if x['target_atom_id'] == need['atom_id'] and x['requested_need'] == need['need']]
    audit = {c['context_id']: sorted([s['artifact_sha256'] for s in c['statements']],
        key=lambda sha: digest({'protocol': 'pair-shadow/v1', 'context_id': c['context_id'], 'statement_sha256': sha})) for c in contexts}
    return dict(schema_version=PROTOCOL, state_ref=view.state_ref.as_dict(), ranking=build_plan(contexts, service_config()),
        known_labels=labels, audit_order=audit, audit_per_context=3,
        required_known_accepted=sum(r['status'] == 'accepted' for rows in labels.values() for r in rows),
        blind_union=True, shared_judgments=True,
        quality_gate='retain_every_known_accepted_and_no_unselected_material_omission',
        efficiency_gate='strict_improvement_in_time_and_cost_per_effective_need_coverage')


def review_request(context, ids, setting):
    from .research_model_ports import GLMEvidenceReviewer
    statements = {s['artifact_sha256']: s for s in context['statements']}
    if not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
        raise StateStoreError('Blind review requires one to three distinct original statements.')
    pairs, prompt = GLMEvidenceReviewer.relation_messages(evidence_plan={'needs': [context['need']]},
        atom_set={'atoms': [context['atom']]}, statements=[statements[key] for key in sorted(ids)])
    # Original Reviewer sees only original scientific input, never selection method or Jev scores.
    messages = [{'role': 'system', 'content': prompt['system']}, {'role': 'user', 'content': prompt['prompt']}]
    parameters = dict(setting['parameters'])
    payload = dict(model=setting['identity']['model_id'], messages=messages,
        max_tokens=parameters['max_tokens'], temperature=parameters['temperature'], **parameters['request_options'])
    if parameters['response_format_json']:
        payload['response_format'] = {'type': 'json_object'}
    return dict(context_id=context['context_id'], ids=sorted(ids), pairs=pairs, messages=messages,
        parameters=parameters, input_bound=len(json.dumps(payload).encode('utf-8')) + 1024)


def blind_plan(protocol, scores):
    if set(scores) != {c['context_id'] for c in protocol['ranking']['contexts']}:
        raise StateStoreError('Scores must cover every frozen context.')
    rows = []
    for context in protocol['ranking']['contexts']:
        key = context['context_id']
        jev = select(context, scores[key])
        baseline = [s['artifact_sha256'] for s in lexical_order(context['atom']['technical_atom'], context['need'], context['statements'])[:3]]
        union = set(jev) | set(baseline)
        audit = [sha for sha in protocol['audit_order'][key] if sha not in union][:protocol['audit_per_context']]
        known = {r['statement_sha256'] for r in protocol['known_labels'][key]}
        unknown = sorted((union | set(audit)) - known)
        rows.append(dict(context_id=key, jev=jev, baseline=baseline, audit=audit,
            review_batches=[unknown[i:i+3] for i in range(0, len(unknown), 3)]))
    return rows


def preview(view, protocol):
    from edara.llm.budget import _policy_price_index, _priced_microusd
    from .run_control import remaining_budget, control_config
    cfg = config(view)
    prices = _policy_price_index(cfg['billing_policy'])
    reviewer = cfg['roles']['scientific_reviewer']
    price = prices[(reviewer['base_url'], reviewer['identity']['model_id'])]
    jev = plan_reservation(protocol['ranking'], service_config(), cfg['billing_policy'])
    reviews = []
    for context in protocol['ranking']['contexts']:
        key = context['context_id']
        known = {r['statement_sha256'] for r in protocol['known_labels'][key]}
        baseline = {s['artifact_sha256'] for s in lexical_order(context['atom']['technical_atom'],context['need'],context['statements'])[:3]}
        # Baseline labels are reusable only if actually present; no assumption about historical coverage.
        maximum = min(len(context['statements']) - len(known), len(baseline-known) + 3 + protocol['audit_per_context'])
        # Serialization is additive over pairs. Build the largest original three-pair payload
        # for a safe bound independent of the unseen scores, retaining all fields.
        candidates = [s['artifact_sha256'] for s in context['statements'] if s['artifact_sha256'] not in known]
        sizes = {sha: review_request(context, [sha], reviewer)['input_bound'] for sha in candidates}
        ordered = sorted(candidates, key=lambda sha: (-sizes[sha], sha))
        for offset in range(0, maximum, 3):
            size = min(3, maximum-offset)
            request = review_request(context, ordered[:size], reviewer)
            cost = _priced_microusd(request['input_bound'], price['input_microusd_per_million_tokens'])
            cost += _priced_microusd(reviewer['parameters']['max_tokens'], price['output_microusd_per_million_tokens'])
            reviews.append(dict(context_id=key, pairs_upper=size, input_bound=request['input_bound'], cost_microusd=cost))
    campaign = Path(cfg['campaign']['directory'])
    ledger = json.loads((campaign/'research.json').read_bytes())
    manifest = json.loads((campaign/'campaign.json').read_bytes())
    bindings = {p.stem: json.loads(p.read_bytes()) for p in (campaign/'bindings/research').glob('*.json')}
    scoped = sum(a['charged_cost_microusd'] for a in ledger['attempts'] if bindings.get(a['reservation_id'],{}).get('scope_id')=='local-comparison')
    unbound = sum(a['charged_cost_microusd'] for a in ledger['attempts'] if a['reservation_id'] not in bindings)
    ceiling = scope_limits(campaign, manifest, cfg['campaign'])['local-comparison']
    remaining = remaining_budget(view)
    total = jev['cost_microusd'] + sum(r['cost_microusd'] for r in reviews)
    calls = jev['calls'] + len(reviews)
    return dict(protocol_sha256=digest(protocol), source_state_ref=protocol['state_ref'],
        current_state_ref=view.state_ref.as_dict(), jev=jev, review_upper=reviews,
        total_requests_upper=calls, total_cost_microusd_upper=total,
        executor_remaining=remaining['executor_calls'], network_remaining=remaining['network_requests'], network_limit=control_config(view)['limits']['max_network_requests'],
        campaign_remaining_microusd=ledger['policy']['max_cost_microusd']-ledger['totals']['charged_cost_microusd'],
        comparison_limit_microusd=ceiling, comparison_spent_microusd=scoped,
        comparison_remaining_microusd=ceiling-scoped-unbound,
        admitted=calls<=remaining['network_requests'] and calls<=remaining['executor_calls'] and total<=ceiling-scoped-unbound
            and total<=ledger['policy']['max_cost_microusd']-ledger['totals']['charged_cost_microusd'],
        automatic_retries=0, evaluation_paid_calls=0,
        suggested_network_limit=control_config(view)['limits']['max_network_requests']+calls,
        suggested_comparison_limit_microusd=((scoped+unbound+total+99999)//100000)*100000)

GRANTS = 'pair_evaluations'
RESULTS = 'pair_evaluation_results'
GRANT_SCHEMA = 'edara.evidence-pair-evaluation-grant/v1'
RESULT_SCHEMA = 'edara.evidence-pair-evaluation-result/v1'
CHAT_SCHEMA = 'edara.evidence-pair-evaluation-context/v1'
ROLE = 'scientific_reviewer'


def grant(view, key):
    ref = view.reference(GRANTS, key)
    if ref is None:
        raise StateStoreError('No frozen paused-evaluation authorization exists.')
    row = json.loads(view.read_blob(ref))
    if row['evaluation_id'] != key or digest(row['protocol']) != key:
        raise StateStoreError('Evaluation authorization identity differs.')
    return row


def score_plan(protocol, index):
    key = digest(protocol)
    return dict(purpose='evidence.pair.rank', policy_version='evidence-pair-evaluation/v1',
        evaluation_id=key, evaluation_batch=index, invocation_id='pair-eval-'+key+':score:'+str(index),
        batches=[protocol['ranking']['batches'][index]])


def result_key(key, kind, index):
    return key+':'+kind+':'+str(index)


def recorded_scores(view, key):
    protocol = grant(view,key)['protocol']
    scores = {c['context_id']: {} for c in protocol['ranking']['contexts']}
    for index,batch in enumerate(protocol['ranking']['batches']):
        row = view.get(RESULTS,result_key(key,'score',index))
        if row is None:
            raise StateStoreError('Evaluation scoring is incomplete; no blind batch may be chosen yet.')
        scores[batch['context_id']].update(row['value'])
    return scores


def review_batches(view,key):
    protocol = grant(view,key)['protocol']
    contexts = {c['context_id']: c for c in protocol['ranking']['contexts']}
    setting = config(view)['roles'][ROLE]
    return [review_request(contexts[r['context_id']],ids,setting)
        for r in blind_plan(protocol,recorded_scores(view,key)) for ids in r['review_batches']]


def validate_chat(value):
    fields = {'schema_version','role','state_ref','model_identity','evaluation_id','batch_index',
        'messages','token_count','capsule_sha256'}
    if (set(value)!=fields or value['schema_version']!=CHAT_SCHEMA or value['role']!=ROLE
            or type(value['batch_index']) is not int or value['batch_index']<0
            or digest({k:v for k,v in value.items() if k!='capsule_sha256'})!=value['capsule_sha256']):
        raise StateStoreError('Evaluation context is invalid.')
    StateRef.parse(value['state_ref'])
    return value


def validate_bound(view,capsule,request=None):
    key = capsule['evaluation_id'] if capsule['schema_version']==CHAT_SCHEMA else capsule.get('plan',{}).get('evaluation_id')
    if key is None:
        return False
    from .evaluation_closure import assert_open
    assert_open(view, key)
    row = grant(view,key)
    if view.get('run_control','current')['status']!='paused':
        raise StateStoreError('Dedicated evaluation must keep the research run paused.')
    if capsule['schema_version']==CHAT_SCHEMA:
        batch = review_batches(view,key)[capsule['batch_index']]
        setting = config(view)['roles'][ROLE]
        if (capsule['messages']!=batch['messages'] or capsule['token_count']!=batch['input_bound']
                or capsule['model_identity']!=setting['identity']):
            raise StateStoreError('Blind review differs from the frozen original scientific input.')
        if request is not None and (request['parameters']!=batch['parameters']
                or request['operation_id']!='pair-eval-'+key+':review:'+str(capsule['batch_index'])):
            raise StateStoreError('Blind review request differs from its authorized batch.')
    else:
        plan = score_plan(row['protocol'],capsule['plan']['evaluation_batch'])
        if (capsule['plan']!=plan or capsule['payload']!=plan['batches'][0]['payload']
                or capsule['invocation_id']!=plan['invocation_id'] or capsule['batch_index']!=0
                or capsule['reservation_bounds']!=plan_reservation(plan,service_config(),config(view)['billing_policy'])):
            raise StateStoreError('Evidence ranking request differs from its authorized full pool.')
    if request is not None:
        from .call_journal import _call_id
        from .run_control import run_usage, control_config
        call_id=_call_id(view.state_ref.run_id,request['operation_id'])
        if view.reference('model_calls',call_id) is None and run_usage(view)['executor_calls']>=control_config(view)['limits']['max_executor_calls']:
            raise StateStoreError('Evaluation executor allowance is exhausted.')
    return True


def permitted_call(view,call):
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    capsule=view.read_object(ObjectRef.parse(request['context_ref']))
    return validate_bound(view,capsule,request)


def permits_ledger(view,ledger):
    return (ledger.scope_id=='local-comparison' and bool(view.references(GRANTS))
        and view.get('run_control','current')['status']=='paused'
        and ledger.binding==config(view)['campaign'] and not ledger.ancestor_scopes)


def validate_result(value):
    if (set(value)!={'schema_version','evaluation_id','kind','index','call_id','value'}
            or value['schema_version']!=RESULT_SCHEMA or value['kind'] not in {'score','review'}
            or type(value['index']) is not int or value['index']<0):
        raise StateStoreError('Evaluation result is invalid.')
    return value


def validate_transition(view,batch):
    for update in batch.updates:
        if update.collection==LIMITS_COLLECTION:
            from .run_control import control_config
            row=validate_limits(view.read_object(update.value))
            if (len(batch.updates)!=1 or update.key!='current' or row['source_state_ref']!=view.state_ref.as_dict()
                    or view.get('run_control','current')['status']!='paused'
                    or row['prior_network_limit']!=control_config(view)['limits']['max_network_requests']):
                raise StateStoreError('Limits amendment must append from the exact paused state.')
        elif update.collection==GRANTS:
            if view.reference(GRANTS,update.key) is not None or len(batch.updates)!=1:
                raise StateStoreError('Evaluation grants are append-only independent records.')
            row=json.loads(view.read_blob(update.value))
            if (set(row)!={'schema_version','evaluation_id','protocol','preview','reason','created_at'}
                    or row['schema_version']!=GRANT_SCHEMA or row['evaluation_id']!=update.key
                    or digest(row['protocol'])!=update.key or not row['reason']
                    or view.get('run_control','current')['status']!='paused'):
                raise StateStoreError('Evaluation grant lacks its exact paused plan.')
            source=StateRef.parse(row['protocol']['state_ref'])
            if source!=view.state_ref_at(source.sequence):
                raise StateStoreError('Evaluation source state differs.')
            expected=capture_protocol(view);expected['state_ref']=source.as_dict()
            if expected!=row['protocol'] or not row['preview']['admitted']:
                raise StateStoreError('Evaluation sources or admission differ.')
        elif update.collection==RESULTS:
            row=validate_result(view.read_object(update.value))
            if (update.key!=result_key(row['evaluation_id'],row['kind'],row['index'])
                    or view.reference(RESULTS,update.key) is not None):
                raise StateStoreError('Evaluation result cannot be replaced.')
            call=view.get('model_calls',row['call_id'])
            if call is None or call['phase']!='received' or not permitted_call(view,call):
                raise StateStoreError('Evaluation result lacks its original received call.')
            if not any(u.collection=='model_calls' and u.key==row['call_id']
                       and view.read_object(u.value)['phase']=='committed' for u in batch.updates):
                raise StateStoreError('Evaluation result must consume its journal response once.')
            request=view.read_object(ObjectRef.parse(call['request_ref']))
            capsule=view.read_object(ObjectRef.parse(request['context_ref']))
            key=capsule.get('evaluation_id') or capsule.get('plan',{}).get('evaluation_id')
            if row['evaluation_id']!=key:
                raise StateStoreError('Evaluation result belongs to another authorization.')
            if row['value']!=decode_call(view,call,row['kind'],row['index']):
                raise StateStoreError('Evaluation result differs from the saved response.')


def decode_call(view,call,kind,index):
    request=view.read_object(ObjectRef.parse(call['request_ref']))
    capsule=view.read_object(ObjectRef.parse(request['context_ref']))
    bound_kind='review' if capsule['schema_version']==CHAT_SCHEMA else 'score'
    bound_index=capsule['batch_index'] if bound_kind=='review' else capsule['plan']['evaluation_batch']
    if kind!=bound_kind or index!=bound_index:
        raise StateStoreError('Evaluation result batch differs from the original call.')
    raw=view.read_blob(ObjectRef.parse(call['response_ref']))
    if kind=='score':
        from .decisions import read_delivery,scores
        response,_=read_delivery(raw,request=request,usage=call['usage'],setting=service_config())
        return scores(response,request['payload'])
    from .model_transport import read_provider_delivery,provider_response_content
    from edara.llm.client import parse_json_response
    response,_=read_provider_delivery(raw,model_id=request['model_identity']['model_id'],usage=call['usage'],view=view)
    payload,_=parse_json_response(provider_response_content(response))
    capsule=view.read_object(ObjectRef.parse(request['context_ref']))
    expected=review_batches(view,capsule['evaluation_id'])[index]['pairs']
    wanted={(r['target_atom']['atom_id'],r['statement']['statement_sha256'],r['requested_need']):r['expected_relation'] for r in expected}
    from .research_evidence_contracts import build_evidence_relation
    seen=set()
    if set(payload)!={'relations'} or not isinstance(payload['relations'],list):
        raise StateStoreError('Blind Reviewer output fields differ.')
    for row in payload['relations']:
        pair=(row['target_atom_id'],row['statement_sha256'],row['requested_need'])
        if pair not in wanted or pair in seen or (row['status']=='accepted' and row['relation']!=wanted[pair]):
            raise StateStoreError('Blind Reviewer changed a pair identity or its requested relation.')
        build_evidence_relation(**row,reviewer_identity=request['model_identity'],reviewer_receipt_sha256=digest(response))
        seen.add(pair)
    if seen!=set(wanted):
        raise StateStoreError('Blind Reviewer did not assess every frozen pair.')
    return payload['relations']


def authorize(store,protocol,*,reason,created_at):
    from .store_v2 import CommitBatch,StateUpdate,canonical_bytes
    from .task_state import CAPSULE_SCHEMA
    key=digest(protocol);view=store.view()
    from .evaluation_closure import assert_open
    assert_open(view, key)
    if view.reference(GRANTS,key) is not None:
        return key
    report=preview(view,protocol)
    if not report['admitted']:
        raise StateStoreError('Complete evaluation exceeds remaining work or comparison money; no grant or call created.')
    row=dict(schema_version=GRANT_SCHEMA,evaluation_id=key,protocol=protocol,preview=report,reason=reason,created_at=created_at)
    ref=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_bytes(row))
    store.commit(view.state_ref,CommitBatch((StateUpdate(GRANTS,key,ref),),reason='pair_evaluation_authorized'))
    return key


def execute(store,protocol,*,replay_only=False,reason=None):
    from .call_journal import ModelCallJournal
    from .store_v2 import StateUpdate
    from .cooperative_pause import check_pause,interrupt_scope
    from .runtime import now
    key=digest(protocol)
    if not replay_only:
        authorize(store,protocol,reason=reason,created_at=now())
    else:
        grant(store.view(),key)
    journal=ModelCallJournal(store)
    def consume(kind,index,call_id):
        row=dict(schema_version=RESULT_SCHEMA,evaluation_id=key,kind=kind,index=index,call_id=call_id,
            value=decode_call(store.view(),journal.record(call_id),kind,index))
        ref=store.put_object('pair_evaluation_result',row)
        journal.commit_science(call_id,[StateUpdate(RESULTS,result_key(key,kind,index),ref)])
    if replay_only:
        # No ledger, client, credentials, state mutation or network in replay mode.
        return replay(store.view(),key)
    # Do the initial, read-only accounting before starting a socket deadline.
    # Nothing is cached across views here; every native send still revalidates.
    import time
    from .run_control import remaining_budget
    started=time.monotonic()
    remaining=remaining_budget(store.view())
    print(json.dumps(dict(event='evaluation_accounting_ready',seconds=time.monotonic()-started,
        state_ref=store.head().as_dict(),remaining=remaining)),flush=True)
    cfg=config(store.view())
    from .campaign_budget import CampaignLedger
    from edara.llm.client import LLMClient
    from edara.network_policy import NetworkPolicy,load_network_policy
    from .decision_transport import NativeDecisionModel
    from .model_transport import JournalModelTransport
    class RawPolicy(NetworkPolicy):
        @property
        def cache_read(self):return False
        @property
        def cache_write(self):return False
    network=RawPolicy(**load_network_policy(cfg,config_dir=store.run_dir).__dict__)
    with CampaignLedger(cfg['campaign'],scope_id='local-comparison',response_model_exception=cfg.get('response_model_exception')) as ledger:
        prior=LLMClient._budget_ledger
        LLMClient.configure_budget(ledger)
        try:
            setting=service_config()
            client=LLMClient(setting['base_url'],'',model=setting['identity']['model_id'],api_key_env=setting['api_key_env'],
                max_retries=0,timeout=setting['timeout_seconds'],network_policy=network,billing_mode='priced')
            scorer=NativeDecisionModel(journal,client=client,ledger=ledger,setting=setting)
            reviewer=cfg['roles'][ROLE];parameters=reviewer['parameters']
            reviewer_client=LLMClient(reviewer['base_url'],'',model=reviewer['identity']['model_id'],api_key_env=reviewer['api_key_env'],
                max_retries=0,timeout=1800,network_policy=network,billing_mode='priced',request_options=parameters['request_options'],
                response_format_json=parameters['response_format_json'],billing_prompt_token_upper_bound=1,
                billing_completion_token_upper_bound=parameters['max_tokens'])
            transport=JournalModelTransport(journal,client=reviewer_client,identity=reviewer['identity'],ledger=ledger)
            with interrupt_scope(store.run_dir,run_id=store.run_id):
                for index in range(len(protocol['ranking']['batches'])):
                    check_pause()
                    if store.view().reference(RESULTS,result_key(key,'score',index)) is not None:continue
                    plan=score_plan(protocol,index);scorer.bind_execution(plan['invocation_id'])
                    scorer.call(plan,0)
                    consume('score',index,scorer.call_ids[-1])
                    print(json.dumps(dict(event='evaluation_score_saved',index=index,call_id=scorer.call_ids[-1])),flush=True)
                score_report=replay(store.view(),key)
                if score_report['known_accepted_missed']:
                    return score_report
                for index,batch in enumerate(review_batches(store.view(),key)):
                    check_pause()
                    if store.view().reference(RESULTS,result_key(key,'review',index)) is not None:continue
                    operation='pair-eval-'+key+':review:'+str(index)
                    call=journal.find_operation(operation)
                    if call is None:
                        capsule=dict(schema_version=CHAT_SCHEMA,role=ROLE,state_ref=store.head().as_dict(),
                            model_identity=reviewer['identity'],evaluation_id=key,batch_index=index,
                            messages=batch['messages'],token_count=batch['input_bound'])
                        capsule['capsule_sha256']=digest(capsule)
                        call_id=journal.prepare(operation,capsule,parameters=parameters)
                    else:call_id=call['call_id']
                    transport.obtain(call_id)
                    consume('review',index,call_id)
                    print(json.dumps(dict(event='evaluation_review_saved',index=index,call_id=call_id)),flush=True)
        finally:
            LLMClient._budget_ledger=prior
    return replay(store.view(),key)


def replay(view,key):
    protocol=grant(view,key)['protocol']
    from .evaluation_closure import closed
    closure = closed(view, key)
    if closure is not None:
        return dict(evaluation_id=key, status='closed_quality_failed', production_enabled=False,
                    closure=closure, verdict='do_not_enable',
                    score_batches_completed=sum(view.reference(RESULTS,result_key(key,'score',i)) is not None
                        for i in range(len(protocol['ranking']['batches']))))
    score_count=sum(view.reference(RESULTS,result_key(key,'score',i)) is not None for i in range(len(protocol['ranking']['batches'])))
    report=dict(evaluation_id=key,score_batches_completed=score_count,score_batches_total=len(protocol['ranking']['batches']),
        status='incomplete',production_enabled=False)
    if score_count!=len(protocol['ranking']['batches']):return report
    rows=blind_plan(protocol,recorded_scores(view,key));batches=review_batches(view,key)
    results=[view.get(RESULTS,result_key(key,'review',i)) for i in range(len(batches))]
    missed=[]
    for row in rows:
        for known in protocol['known_labels'][row['context_id']]:
            if known['status']=='accepted' and known['statement_sha256'] not in row['jev']:
                missed.append(dict(context_id=row['context_id'],statement_sha256=known['statement_sha256'],relation=known['relation']))
    report.update(blind_review_batches_total=len(batches),blind_review_batches_completed=sum(r is not None for r in results),
        known_accepted_total=protocol['required_known_accepted'],known_accepted_missed=missed)
    if missed:
        report.update(status='quality_failed',quality_gate_known_accepted=False,
            verdict='do_not_enable_or_resume',blind_plan=rows)
        return report
    if all(r is not None for r in results):
        report.update(status='judgments_complete',quality_gate_known_accepted=not missed,
            verdict='requires_quality_and_efficiency_report',blind_plan=rows)
    return report


from .store_v2 import ObjectCodec
CODECS=(ObjectCodec('context_capsule',CHAT_SCHEMA,validate_chat),
        ObjectCodec('pair_evaluation_result',RESULT_SCHEMA,validate_result))


def executor_usage(view):
    from .call_journal import _call_id
    total=0
    for key,_ in view.references(GRANTS):
        row=grant(view,key)
        for i in range(len(row['protocol']['ranking']['batches'])):
            operation='pair-eval-'+key+':score:'+str(i)+':model:'+SERVICE+':0'
            total+=view.reference('model_calls',_call_id(view.state_ref.run_id,operation)) is not None
        # The pre-send bound covers all possible blind batches, including incomplete scoring.
        for i in range(len(row['preview']['review_upper'])):
            operation='pair-eval-'+key+':review:'+str(i)
            total+=view.reference('model_calls',_call_id(view.state_ref.run_id,operation)) is not None
    return total

LIMITS_COLLECTION='pair_evaluation_limits'
LIMITS_SCHEMA='edara.evidence-pair-evaluation-limits/v1'


def effective_limits(view,control):
    row=view.get(LIMITS_COLLECTION,'current')
    if row is None:return control
    return dict(control,limits=dict(control['limits'],max_network_requests=row['network_limit']))


def scope_limits(root,manifest,binding):
    limits=dict(manifest.get('scope_limits_microusd',{}))
    path=Path(root)/'scope-limit-amendments'
    previous=None
    for p in sorted(path.glob('*.json')):
        row=json.loads(p.read_bytes())
        if (set(row)!={'schema_version','binding','previous_sha256','scope_id','before','after','reason','created_at'}
                or row['schema_version']!='edara.campaign-scope-limit-amendment/v1'
                or row['binding']!=binding or row['previous_sha256']!=previous
                or row['scope_id']!='local-comparison' or limits.get(row['scope_id'])!=row['before']
                or type(row['after']) is not int or not row['before']<row['after']<=manifest['policy']['max_cost_microusd']
                or not row['reason']):
            raise StateStoreError('Campaign comparison amendment is invalid.')
        limits[row['scope_id']]=row['after'];previous=digest(row)
    return limits


def apply_limits(store,*,network_limit,comparison_limit,expected_state,reason,created_at):
    from .run_control import control_config
    from .store_v2 import CommitBatch,StateUpdate
    from .campaign_budget import _directory,_lock
    from edara.artifacts import atomic_write_json
    view=store.view()
    if view.state_ref!=StateRef.parse(expected_state) or view.get('run_control','current')['status']!='paused':
        raise StateStoreError('Limits require the exact current paused StateRef.')
    cfg=config(view);binding=cfg['campaign'];root=_directory(binding['directory'])
    old=control_config(view)['limits']['max_network_requests']
    if type(network_limit) is not int or network_limit<=old or not reason:
        raise StateStoreError('Explicit network-limit increase and reason required.')
    with _lock(root,'research'):
        manifest=json.loads((root/'campaign.json').read_bytes())
        before=scope_limits(root,manifest,binding)['local-comparison']
        if type(comparison_limit) is not int or not before<=comparison_limit<=manifest['policy']['max_cost_microusd']:
            raise StateStoreError('Comparison ceiling must fit the original total budget.')
        if comparison_limit>before:
            folder=root/'scope-limit-amendments';folder.mkdir(exist_ok=True)
            prior=sorted(folder.glob('*.json'))
            amendment=dict(schema_version='edara.campaign-scope-limit-amendment/v1',binding=binding,
                previous_sha256=None if not prior else digest(json.loads(prior[-1].read_bytes())),scope_id='local-comparison',
                before=before,after=comparison_limit,reason=reason,created_at=created_at)
            atomic_write_json(folder/(str(len(prior)+1).zfill(6)+'.json'),amendment)
        row=dict(schema_version=LIMITS_SCHEMA,source_state_ref=view.state_ref.as_dict(),
            prior_network_limit=old,network_limit=network_limit,comparison_limit_microusd=comparison_limit,
            reason=reason,created_at=created_at)
        ref=store.put_object('pair_evaluation_limits',row)
        store.commit(view.state_ref,CommitBatch((StateUpdate(LIMITS_COLLECTION,'current',ref),),reason='pair_evaluation_limits_authorized'))
    return row


def validate_limits(value):
    if (set(value)!={'schema_version','source_state_ref','prior_network_limit','network_limit','comparison_limit_microusd','reason','created_at'}
            or value['schema_version']!=LIMITS_SCHEMA
            or any(type(value[k]) is not int or value[k]<=0 for k in ('prior_network_limit','network_limit','comparison_limit_microusd'))
            or value['network_limit']<=value['prior_network_limit'] or not value['reason']):
        raise StateStoreError('Comparison limits are invalid.')
    StateRef.parse(value['source_state_ref'])
    return value


CODECS=(*CODECS,ObjectCodec('pair_evaluation_limits',LIMITS_SCHEMA,validate_limits))
