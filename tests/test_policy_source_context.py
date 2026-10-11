"""P222-X2 fixed offline cases; no model/network credentials or real research."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest
import control_fixture as f
from edara.agent import policy_source_context as sources
from edara.agent.contracts import canonical_json_bytes
from edara.agent.native_policy import NativePolicyModel
from edara.agent.research_context import NativeResearchContext, validate_native_context_transition
from edara.agent.research_memory import CAPSULE_V5_CODEC, context_query
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from test_agent_output_feedback import Transport, PARAMETERS
from test_agent_material_selection import _selection


def open_store(path, *, create=False):
    kwargs = dict(codecs=(*f.CODECS, CAPSULE_V5_CODEC, sources.CODEC),
        validators=f.VALIDATORS | {'policy_sources': sources.validate_transition,
                                  'native_context': validate_native_context_transition})
    if create:
        return AgentStateStoreV2.create(path, source_manifest={'fixture': 'P222-X2 offline source readback'}, **kwargs)
    return AgentStateStoreV2.open(path, writable=True, **kwargs)


def setup(store, *, initialize=False):
    original = f.initialize_task
    def initialize_sources(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['policy_source_context'] = sources.configuration()
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        root['objective'] = 'Test bounded research scope synthetic throughput algorithm'
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['policy']['context_batch_target'] = 1
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        original(store, root)
    with patch.object(f, 'initialize_task', initialize_sources):
        old, policy, _, reviewer, _ = f.setup(store, initialize=initialize)
    context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0, len(text))], mode='lexical_baseline')
    from edara.agent.native_loop import NativeResearchLoop
    loop = NativeResearchLoop(store, registry=old.registry, model_ports=(reviewer.model,), research_context=context)
    reviewer.model.context_factory = context
    policy.context_factory = context
    return loop, policy, context


def test_config_is_explicit_and_frozen():
    from edara.agent.runtime_config import template
    assert 'policy_source_context' not in template()
    assert template(policy_source_context=True)['policy_source_context'] == sources.configuration()
    for invalid in (None, {}, sources.configuration() | {'max_read_requests': 2}):
        with pytest.raises(StateStoreError):
            sources.validate_config(invalid)


def test_native_readback_commits_and_replays(tmp_path):
    observed = []
    def read(prompt):
        body = json.loads(prompt)
        available = body['source_context']['available_sources']
        assert available, body['source_context']
        observed.append(available[0]['fragment_id'])
        return json.dumps(dict(context_action='read_sources', fragment_ids=observed))
    def choose(prompt):
        body = json.loads(prompt)
        rows = body['source_readback']
        assert [r['fragment_id'] for r in rows] == observed
        assert rows[0]['text']
        return _selection(prompt)
    with open_store(tmp_path, create=True) as store:
        loop, initial, context = setup(store, initialize=True)
        before = store.head()
        try:
            loop.step(created_at=f.NOW, policy_model=initial)
            transport = Transport(store, f.POLICY_IDENTITY, [read, choose])
            policy = NativePolicyModel(transport, context_factory=context, parameters=PARAMETERS)
            turn = loop.select_next(created_at=f.NOW, policy_model=policy)
            assert turn is not None
            assert transport.sends == 2
            assert all(transport.journal.record(i)['phase'] == 'committed' for i in policy.last_call_ids)
            assert len(policy.last_call_ids) == 2
            ref = store.view().reference(sources.COLLECTION, next(k for k,_ in store.view().references(sources.COLLECTION)
                if store.view().get(sources.COLLECTION,k)['pages'][0]['directory']))
            record = store.read_object(ref)
            descriptor = record['pages'][0]['directory'][0]['descriptor']
            source_view = store.view().at(StateRef.parse(record['source_state_ref']))
            assert sources._text(source_view,descriptor)
            with pytest.raises(StateStoreError):
                sources.capture(store.view().at(before),record,ref,
                    page=0,read_ids=[],previous=None,attempt=0)
            initial_view = store.view().at(before)
            initial_sources = {r.sha256 for _,r in initial_view.references('action_attempts')}
            future = next(row['descriptor'] for row in record['pages'][0]['directory']
                if row['descriptor']['source_ref']['sha256'] not in initial_sources
                and row['descriptor']['source_ref']['sha256'] in
                    {r.sha256 for _,r in source_view.references('action_attempts')})
            with pytest.raises(StateStoreError):
                sources._text(initial_view,future)
            from edara.agent.research_memory import _memory_id
            for field, value in [('text_field','/missing'),('end',descriptor['end']+100000),
                                 ('text_sha256','a'*64),('status','invalidated')]:
                bad = descriptor | {field:value}
                bad['memory_id'] = _memory_id(bad)
                with pytest.raises(StateStoreError):
                    sources._text(source_view,bad)
            bad = deepcopy(descriptor)
            bad['source_ref']['run_id'] = 'another-run'
            bad['memory_id'] = _memory_id(bad)
            with pytest.raises(StateStoreError):
                sources._text(source_view,bad)
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()


def case(monkeypatch, *, copies=2, optional_target=None, length=600, timings=None):
    """Small independent fixture for transformation/admission, not native acceptance."""
    from types import SimpleNamespace
    from edara.agent import research_context, research_memory_sources
    from edara.agent.research_memory import MemoryHit, MemoryQuery, MemoryResult, build_memory_item, build_context_capsule
    from edara.agent.research_context import request_token_upper_bound
    from edara.agent.store_v2 import StateRef, digest
    from edara.agent.context_encoding import LITERAL_WIRE
    texts = [('required', 'Goal; unresolved duty: verify units; constraint: remain offline.')]
    texts += [('tool', 'download failed; preserve retries and fees. ' + 'x' * length)] * copies
    texts += [('tool', 'download failed; different condition. ' + 'x' * length)]
    texts += [('science', 'Old conclusion A is overturned by B; retain both source versions.'),
              ('science', 'Definition: the analysis unit is a project, not repeated calls.'),
              ('science', 'Support is conditional. ' + 'z' * length + ' Final counterevidence: effect reversed.'),
              ('science', 'Unresolved: independently verify the reference before evaluation.')]
    hits, by_ref, tool_refs = [], {}, []
    for index, (kind, text) in enumerate(texts):
        ref = ObjectRef('fixture', 'source', 'fixture.'+kind+'/v1', digest([index,text]), len(text.encode()))
        by_ref[ref.sha256] = text
        if kind == 'tool':
            tool_refs.append((str(index), ref))
        descriptor = build_memory_item(source_ref=ref, text_field='/text', source_text=text, start=0,
            end=len(text), roles=['policy'], research_scope='scope')
        hits.append(MemoryHit(descriptor['memory_id'], None, ref, text, 0, len(text), 'active', 1., index==0, '/text', descriptor))
    state = StateRef('fixture', 1, 'a'*64)
    view = SimpleNamespace(state_ref=state, references=lambda name: tool_refs if name=='action_attempts' else [],
                           at=lambda ref: view)
    monkeypatch.setattr(research_context, 'validate_source_coverage', lambda *args, **kwargs: None)
    monkeypatch.setattr(research_memory_sources, 'native_source_text',
        lambda view,item,**kwargs: by_ref[item['source_ref']['sha256']][item['start']:item['end']])
    result = MemoryResult(MemoryQuery(state, 'policy', 'scope', 'goal', (hits[0].memory_id,)), 'b'*64, tuple(hits), 'lexical_baseline')
    from time import perf_counter
    started = perf_counter()
    base = build_context_capsule(result, instructions='Keep complete constraints.', model_identity={'model':'fixture'},
        count_tokens=request_token_upper_bound, tokenizer_identity={'algorithm':'utf8-bytes-plus-framing/v1'},
        token_limit=40000, request_token_limit=40000, request_prompt=json.dumps({'policy_view':{'goal':'fixed'}}),
        compact_request=True, capture_sources=True, wire_encoding=LITERAL_WIRE, optional_token_target=optional_target)
    captured = perf_counter()
    part = sources.organize(view, base)
    if timings is not None:
        timings.update(baseline_capture_ms=(captured-started)*1000, organize_ms=(perf_counter()-captured)*1000)
    ref = ObjectRef('fixture', 'policy_source_catalogue', sources.CATALOGUE, 'c'*64, 1)
    record = dict(source_state_ref=state.as_dict(), pages=[part], policy_view_ref=ref.as_dict())
    return view, record, ref, hits


def write_overhead_report(path):
    """Repeatable offline measurement; no HTTP client, provider or credentials."""
    from pathlib import Path
    from time import perf_counter
    from edara.agent.context_encoding import capsule_body
    from edara.llm.request_wire import encode_request_payload, UTF8_JSON
    def message_bytes(capsule):
        return sum(len(m['content'].encode()) for m in capsule['messages'])
    def http_bytes(capsule):
        payload=dict(model='fixture',messages=capsule['messages'],max_tokens=128,
                     temperature=0,response_format={'type':'json_object'})
        return len(encode_request_payload(payload,UTF8_JSON))
    rows=[]
    fixtures=[('large_exact_duplicates',dict(copies=12,length=1200),False),
              ('short_exact_duplicates',dict(copies=2,length=8),False),
              ('no_duplicates',dict(copies=1,length=600),False),
              ('omitted_then_read',dict(copies=1,length=600,optional_target=1),True)]
    for name,kwargs,read in fixtures:
        timing={}
        with pytest.MonkeyPatch.context() as patcher:
            view,record,ref,_=case(patcher,**kwargs,timings=timing)
            base=record['pages'][0]['base']
            start=perf_counter()
            first=sources.capture(view,record,ref,page=0,read_ids=[],previous=None,attempt=0)
            requests=[first]
            ids=[]
            if read:
                ids=[r['fragment_id'] for r in json.loads(context_query(first))['source_context']['available_sources']]
                requests.append(sources.capture(view,record,ref,page=0,read_ids=ids,
                    read_page=0,previous='call',attempt=0))
            capture_ms=(perf_counter()-start)*1000
            rows.append(dict(case=name,source='synthetic fixed engineering fixture',
                baseline_request_bytes=message_bytes(base),new_total_request_bytes=sum(map(message_bytes,requests)),
                delta_request_bytes=sum(map(message_bytes,requests))-message_bytes(base),
                baseline_http_body_bytes=http_bytes(base),new_total_http_body_bytes=sum(map(http_bytes,requests)),
                baseline_input_upper_bound=base['token_count'],new_total_input_upper_bound=sum(c['token_count'] for c in requests),
                baseline_selected_text_bytes=sum(len(r[3].encode()) for r in capsule_body(base)['sources']),
                new_first_selected_text_bytes=sum(len(r[3].encode()) for r in capsule_body(first)['sources']),
                baseline_policy_requests=1,new_policy_requests=len(requests),read_requests=int(read),read_fragments=len(ids),
                folded_occurrences=sum(len(g['occurrences'])-1 for g in record['pages'][0]['folds']),
                baseline_capture_ms=round(timing['baseline_capture_ms'],3),
                added_organize_and_capture_ms=round(timing['organize_ms']+capture_ms,3),
                actual_model_cost_microusd=0,unknown_cost_microusd=0))
    value=dict(schema_version='edara.p222-context-overhead/v1',cases=rows,
        scope='Offline fixed fixture. request_bytes counts message content; http_body_bytes uses production UTF8 JSON serialization including the fixed provider envelope, excluding headers/TLS/responses. Input upper bounds are bytes-plus-framing, not provider tokens. Timings are one local sample: baseline capture vs added organize/capture/readback, not network/model latency. No quality or monetary-savings claim.')
    Path(path).write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf-8')
    return value


def test_exact_folding_preserves_similar_scientific_and_required_material(monkeypatch):
    from edara.agent.context_encoding import capsule_body
    view, record, ref, hits = case(monkeypatch, copies=4)
    part = record['pages'][0]
    assert len(part['folds']) == 1 and len(part['folds'][0]['occurrences']) == 4
    assert {i['memory_id'] for i in part['selected']} == {h.memory_id for h in [hits[0], hits[1], *hits[5:]]}
    output = sources.capture(view, record, ref, page=0, read_ids=[], previous=None, attempt=0)
    rows = capsule_body(output)['sources']
    for text in [hits[0].text, *(h.text for h in hits[5:])]:
        assert any(row[3] == text for row in rows)
    assert output['required_ids'] == part['base']['required_ids']
    assert len(output['omitted_fragments']) == 3
    assert len({o['source_ref']['sha256'] for o in part['folds'][0]['occurrences']}) == 4


def test_readback_is_exact_and_capacity_counts_all_text(monkeypatch):
    from edara.agent.research_memory import ContextBudgetExceeded
    from edara.agent.store_v2 import digest
    view, record, ref, hits = case(monkeypatch, optional_target=1)
    first = sources.capture(view, record, ref, page=0, read_ids=[], previous=None, attempt=0)
    meta = json.loads(context_query(first))['source_context']
    ids = [r['fragment_id'] for r in meta['available_sources']]
    output = sources.capture(view, record, ref, page=0, read_ids=ids, read_page=0, previous='call', attempt=0)
    rows = json.loads(context_query(output))['source_readback']
    assert [r['text'] for r in rows] == [h.text for h in hits[1:]]
    base = record['pages'][0]['base']
    base['token_limit'] = output['token_count'] - 1
    base['retrieval_token_limit'] = base['token_limit']
    base['capsule_sha256'] = digest({k:v for k,v in base.items() if k!='capsule_sha256'})
    with pytest.raises(ContextBudgetExceeded, match='Complete Policy'):
        sources.capture(view, record, ref, page=0, read_ids=ids, read_page=0, previous='call', attempt=0)


@pytest.mark.parametrize('payload', [
    {'context_action':'read_sources','fragment_ids':[]},
    {'context_action':'read_sources','fragment_ids':['f0','f0']},
    {'context_action':'read_sources','fragment_ids':['f99']},
    {'context_action':'read_sources','fragment_ids':['f0'],'path':'arbitrary'},
])
def test_readback_rejects_invalid_or_invented_selection(payload):
    meta = dict(page=0, read_ids=[], read_page=None, available_sources=[dict(fragment_id='f0')])
    with pytest.raises(ValueError):
        sources._next(dict(paged=False,pages=[{}]), meta, payload)


def test_readback_limit_survives_material_page_navigation():
    record = dict(paged=True,pages=[{},{}])
    meta = dict(page=0,read_ids=['f0'],read_page=0,available_sources=[])
    assert sources._next(record, meta, {'context_action':'next_page'}) == (1,['f0'],0,0)
    with pytest.raises(ValueError):
        sources._next(record, meta | {'page':1}, {'context_action':'read_sources','fragment_ids':['f0']})


@pytest.mark.parametrize('boundary', ['read_received','read_assembled','final_received'])
def test_native_reopen_never_resends_saved_calls(tmp_path, monkeypatch, boundary):
    sent = []
    def read(prompt):
        sent.append('read')
        ids = [json.loads(prompt)['source_context']['available_sources'][0]['fragment_id']]
        return json.dumps(dict(context_action='read_sources',fragment_ids=ids))
    def choose(prompt):
        sent.append('choose')
        assert json.loads(prompt)['source_readback'][0]['text']
        return _selection(prompt)
    with open_store(tmp_path,create=True) as store:
        loop, initial, context = setup(store,initialize=True)
        try:
            loop.step(created_at=f.NOW,policy_model=initial)
            transport = Transport(store,f.POLICY_IDENTITY,[read,choose])
            policy = NativePolicyModel(transport,context_factory=context,parameters=PARAMETERS)
            if boundary=='read_received':
                transport.interrupt=True
            elif boundary=='read_assembled':
                prepare=transport.journal.prepare
                def interrupted_prepare(op,capsule,**kwargs):
                    if 'source_readback' in json.loads(context_query(capsule)):
                        raise InterruptedError('original text assembled before next prepare')
                    return prepare(op,capsule,**kwargs)
                monkeypatch.setattr(transport.journal,'prepare',interrupted_prepare)
            else:
                save=transport.journal.save_response
                def interrupted_save(identifier,raw,**kwargs):
                    result=save(identifier,raw,**kwargs)
                    if len(sent)==2:
                        raise InterruptedError('final response saved')
                    return result
                monkeypatch.setattr(transport.journal,'save_response',interrupted_save)
            with pytest.raises(InterruptedError):
                loop.select_next(created_at=f.NOW,policy_model=policy)
            assert sent == (['read','choose'] if boundary=='final_received' else ['read'])
        finally:
            context.close()
    with open_store(tmp_path) as store:
        loop, _, context = setup(store)
        try:
            transport=Transport(store,f.POLICY_IDENTITY,[] if boundary=='final_received' else [choose])
            policy=NativePolicyModel(transport,context_factory=context,parameters=PARAMETERS)
            assert policy.pending_view() is not None
            assert loop.select_next(created_at=f.NOW,policy_model=policy) is not None
            assert sent==['read','choose']
            assert transport.sends==(0 if boundary=='final_received' else 1)
            assert len(policy.last_call_ids)==2
            assert all(transport.journal.record(i)['phase']=='committed' for i in policy.last_call_ids)
            assert store.verify()['verdict']=='passed'
        finally:
            context.close()


def test_native_pagination_retains_readback_and_single_read_allowance(tmp_path):
    from edara.agent.research_memory import ContextBudgetExceeded
    visited=[]
    def response(prompt):
        body=json.loads(prompt)
        meta=body['source_context']
        visited.append((meta['page'],bool(meta['read_ids'])))
        if not meta['read_ids']:
            return json.dumps(dict(context_action='read_sources',fragment_ids=[meta['available_sources'][0]['fragment_id']]))
        assert body['source_readback'][0]['text'] and not meta['available_sources']
        if meta['page']+1 < body['catalogue_page']['total_pages']:
            return json.dumps({'context_action':'next_page'})
        return json.dumps(dict(schema_version='edara.agent-policy-decision/v3',
            decision_type='pause',selected_action_id='action-pause',material_ids=[],
            reason_code='fixture_final_page',research_intent=None))
    with open_store(tmp_path,create=True) as store:
        loop,initial,context=setup(store,initialize=True)
        try:
            loop.step(created_at=f.NOW,policy_model=initial)
            # A fixed two-material menu isolates navigation from research work.
            # Normal turn commit is covered by the native readback test above.
            from test_agent_policy_adapter import _native_view
            from edara.agent.policy import POLICY_VIEW_V4_SCHEMA, validate_agent_policy_view_v3
            from edara.agent.store_v2 import digest
            materials=[]
            for i in range(2):
                binding=dict(dependencies=[f'node-{i}'],material_ids=[],query_index=i)
                materials.append(dict(material_id='m-'+digest(dict(capability='literature.search',**binding))[:16],
                    capability_id='literature.search',binding=binding,description=f'Fixed material {i}'))
            fixed=validate_agent_policy_view_v3(_native_view() | dict(schema_version=POLICY_VIEW_V4_SCHEMA,
                source_state_ref=store.head().as_dict(),materials=materials))
            def paged(view,**kwargs):
                body=json.loads(kwargs['prompt'])
                if body.get('policy_view',{}).get('materials') and 'catalogue_page' not in body:
                    raise ContextBudgetExceeded('Fixed fixture exercises catalogue pagination.')
                return context(view,**kwargs)
            transport=Transport(store,f.POLICY_IDENTITY,[response]*20)
            policy=NativePolicyModel(transport,context_factory=paged,parameters=PARAMETERS)
            assert policy.decide(fixed)['selected_action_id']=='action-pause'
            assert visited[0]==(0,False) and visited[1]==(0,True)
            assert all(read for _,read in visited[1:])
            assert visited[-1][0]>=1
            assert store.verify()['verdict']=='passed'
        finally:
            context.close()
