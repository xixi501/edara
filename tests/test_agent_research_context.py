"""Native source/role/context integration; no external provider or model."""
import json
import pytest
import control_fixture as f
from edara.agent.native_loop import NativeResearchLoop
from edara.agent.research_context import NativeResearchContext, validate_native_context_transition
from edara.agent.research_memory import (CAPSULE_V2_CODEC, CAPSULE_V4_CODEC, MemoryQuery, ResearchMemoryIndex,
    MemoryResult, build_context_capsule, build_memory_item, context_query)
from edara.agent.research_memory_sources import DerivedMemorySources, material_catalog, native_source_text, text_fields
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateRef, StateStoreError
from edara.agent.task_state import read_task_root


def spans(text):
    return [(0,len(text))]


def test_derived_sources_are_incremental_and_never_commit_memory(tmp_path, monkeypatch):
    from edara.agent.research_memory_sources import DerivedMemorySources
    from edara.agent.store_v2 import StateReadView

    with create(tmp_path/'run') as store:
        old_loop, policy, _, reviewer, _ = f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        loop = NativeResearchLoop(store, registry=old_loop.registry, model_ports=(reviewer.model,), research_context=context)
        policy.context_factory = context
        reviewer.model.context_factory = context
        sources = DerivedMemorySources(tmp_path/'index.sqlite3')
        try:
            before = store.head()
            assert sources.synchronize(store.view(), chunk_spans=spans) > 0
            assert store.head() == before
            assert list(store.view().references('memories')) == []
            original = StateReadView.read_object
            reads = []
            def record(view, ref):
                reads.append(ref.sha256)
                return original(view, ref)
            monkeypatch.setattr(StateReadView, 'read_object', record)
            assert sources.synchronize(store.view(), chunk_spans=spans) == 0
            assert reads == []
            topic_ids = {ref.sha256 for _, ref in store.view().references('inputs')}
            for _ in range(5):
                assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
                if list(store.view().references('executions')):
                    break
            assert list(store.view().references('executions'))
            current = store.head()
            reads.clear()
            assert sources.synchronize(store.view(), chunk_spans=spans) > 0
            assert not topic_ids.intersection(reads)
            assert store.head() == current
            assert list(store.view().references('memories')) == []
            rebuilt = DerivedMemorySources()
            try:
                rebuilt.synchronize(store.view(), chunk_spans=spans)
                assert rebuilt.catalog() == sources.catalog()
                assert rebuilt.records(role='policy', source_sha256s=set(rebuilt.catalog())) == sources.records(
                    role='policy', source_sha256s=set(sources.catalog()))
            finally:
                rebuilt.close()
        finally:
            sources.close()
            context.close()


def test_derived_vectors_survive_reopen_without_reencoding(tmp_path):
    from edara.agent.research_memory_sources import DerivedMemorySources
    from test_agent_research_memory import FixtureEncoder

    with create(tmp_path/'run') as store:
        f.setup(store, initialize=True)
        encoder = FixtureEncoder()
        path = tmp_path/'index.sqlite3'
        scope = read_task_root(store.view())['task_id']
        expected = None
        for role in ('policy', 'proposer'):
            sources = DerivedMemorySources(path)
            try:
                sources.synchronize(store.view(), chunk_spans=spans)
                index = ResearchMemoryIndex.from_sources(store.view(), sources, role=role,
                    research_scope=scope, encoder=encoder, mode='hybrid', source_sha256s=set(sources.catalog()))
                index.query(MemoryQuery(store.head(), role, scope, 'fixed question', (), limit=10))
                if expected is None:
                    expected = list(encoder.seen)
                    assert expected and len(expected) == len(set(expected))
                else:
                    assert encoder.seen == expected
                index._encode_cached(['same fragment', 'same fragment'])
                if role == 'policy':
                    expected.append('same fragment')
                assert encoder.seen == expected
            finally:
                sources.close()


def test_derived_relations_retire_incrementally_and_match_rebuild(tmp_path):
    import evidence_fixture as e
    from edara.agent.research_memory_sources import DerivedMemorySources
    with e.open_store(tmp_path/'run', create=True) as store:
        registry, reviewer, _ = e.setup(store, initialize=True)
        e.execute(store, *e.until_review(store, registry, reviewer), reviewer)
        e.second_branch(store, registry, reviewer)
        sources = DerivedMemorySources(tmp_path/'index.sqlite3')
        rebuilt = DerivedMemorySources()
        historical = DerivedMemorySources()
        def snapshot(index):
            return {key: json.loads(raw) for key, raw in index.connection.execute(
                'SELECT memory_id,payload FROM chunks')}
        try:
            sources.synchronize(store.view(), chunk_spans=spans)
            before = store.head()
            original = snapshot(sources)
            original_links = {key for key, in sources.connection.execute('SELECT evidence_id FROM evidence_links')}
            assert any(item['relations'] for item in original.values())
            e.retire_first_branch(store, registry, reviewer)
            sources.synchronize(store.view(), chunk_spans=spans)
            current = snapshot(sources)
            from edara.agent.evidence_state import read_evidence
            current_links = {key for key, in sources.connection.execute('SELECT evidence_id FROM evidence_links')}
            assert original_links - current_links
            assert current_links == {row['evidence_id'] for row in read_evidence(store.view())}
            assert any(item['relations'] for item in current.values())
            rebuilt.synchronize(store.view(), chunk_spans=spans)
            assert snapshot(rebuilt) == current
            assert rebuilt.catalog() == sources.catalog()
            historical.synchronize(store.view(before), chunk_spans=spans)
            assert snapshot(historical) == original
            assert not store.view().references('memories')
            assert store.verify()['verdict'] == 'passed'
        finally:
            sources.close()
            rebuilt.close()
            historical.close()


def test_scoped_index_reads_do_not_decode_unrelated_fragments(tmp_path):
    from edara.agent.research_memory_sources import DerivedMemorySources
    with create(tmp_path/'run') as store:
        f.setup(store, initialize=True)
        sources = DerivedMemorySources()
        try:
            sources.synchronize(store.view(), chunk_spans=spans)
            scope = set(sources.catalog())
            expected = sources.records(role='policy', source_sha256s=scope)
            assert expected
            with sources.connection:
                sources.connection.execute('INSERT INTO chunks VALUES (?,?,?,?)',
                    ('unrelated-fragment', 'f'*64, b'unreadable unrelated payload', 'unrelated text'))
            assert sources.records(role='policy', source_sha256s=scope) == expected
            assert sources.records(role='policy', source_sha256s=set()) == {}
        finally:
            sources.close()


def test_derived_source_refresh_rolls_back_partial_chunks(tmp_path):
    from edara.agent.research_memory_sources import DerivedMemorySources

    with create(tmp_path/'run') as store:
        f.setup(store, initialize=True)
        before = store.head()
        sources = DerivedMemorySources(tmp_path/'index.sqlite3')
        def interrupted(text):
            yield (0, len(text))
            raise RuntimeError('interrupted index write')
        try:
            with pytest.raises(RuntimeError, match='interrupted index write'):
                sources.synchronize(store.view(), chunk_spans=interrupted)
            assert sources.state_ref is None and sources.catalog() == {}
            assert sources.synchronize(store.view(), chunk_spans=spans) > 0
            assert sources.state_ref == before == store.head()
        finally:
            sources.close()


@pytest.mark.parametrize('version', [0, 99])
def test_derived_index_format_requires_explicit_rebuild(tmp_path, version):
    import sqlite3
    from edara.agent.research_memory_sources import DerivedMemorySources

    path = tmp_path/'index.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE original(value TEXT)')
        connection.execute("INSERT INTO original VALUES ('preserved')")
        connection.execute('PRAGMA user_version=' + str(version))
    with pytest.raises(StateStoreError, match='rebuild-index'):
        DerivedMemorySources(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute('SELECT value FROM original').fetchall() == [('preserved',)]
        assert connection.execute('PRAGMA user_version').fetchone()[0] == version


def test_historical_context_preserves_current_index_and_avoids_future_materials(tmp_path):
    with create(tmp_path/'run') as store:
        old_loop, policy, _, reviewer, _ = f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        loop = NativeResearchLoop(store, registry=old_loop.registry, model_ports=(reviewer.model,), research_context=context)
        policy.context_factory = context
        reviewer.model.context_factory = context
        old = store.head()
        try:
            for _ in range(5):
                loop.step(created_at=f.NOW, policy_model=policy)
                if store.view().references('executions'):
                    break
            assert store.view().references('executions')
            context.synchronize(store)
            current = context.sources.state_ref
            records = context.sources.records(role='policy', source_sha256s=set(context.sources.catalog()))
            capsule = context(store.view(old), role='policy', system='Select the next research action.',
                              prompt='Review the topic.', identity=f.POLICY_IDENTITY)
            assert capsule['state_ref'] == old.as_dict()
            assert {ref['sha256'] for ref in capsule['source_refs']} <= {
                ref.sha256 for _, ref in store.view(old).references('inputs')}
            assert context.sources.state_ref == current == store.head()
            assert records == context.sources.records(role='policy', source_sha256s=set(context.sources.catalog()))
        finally:
            context.close()


def test_capacity_probe_omits_optional_hits_without_relaxing_required_coverage(tmp_path):
    from edara.agent.research_memory import ContextBudgetExceeded
    with create(tmp_path/'run') as store:
        old_loop, policy, _, reviewer, _ = f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        loop = NativeResearchLoop(store, registry=old_loop.registry,
                                  model_ports=(reviewer.model,), research_context=context)
        policy.context_factory = context
        reviewer.model.context_factory = context
        for _ in range(5):
            loop.step(created_at=f.NOW, policy_model=policy)
            if store.view().references('executions'):
                break
        arguments = dict(role='policy', system='Select a research action.',
                         prompt='Review the topic.', identity=f.POLICY_IDENTITY)
        before = store.head()
        try:
            full = context(store.view(), **arguments)
            assert any(item['memory_id'] not in full['required_ids'] for item in full['fragments'])
            low, high = 1, full['token_count']
            while low < high:
                middle = (low + high) // 2
                try:
                    context.for_capacity(store.view(), **arguments, input_limit=middle)
                    high = middle
                except ContextBudgetExceeded:
                    low = middle + 1
            probe = context.for_capacity(store.view(), **arguments, input_limit=low)
            assert probe['token_count'] < full['token_count']
            assert probe['required_ids'] == full['required_ids']
            assert probe['omitted_fragments']
            from edara.agent.research_context import validate_source_coverage
            validate_source_coverage(store.view(), probe, invocation=None)
            with pytest.raises(ContextBudgetExceeded):
                context.for_capacity(store.view(), **arguments, input_limit=low - 1)
            # A large mandatory request may exceed the soft target, but must
            # not fill the remaining hard window with optional retrieval.
            large = context(store.view(), **dict(arguments, prompt='Research question. ' * 500))
            assert large['token_count'] > 6000
            assert large['required_ids'] == full['required_ids']
            assert {item['memory_id'] for item in large['fragments']} == set(large['required_ids'])
            assert large['omitted_fragments']
            validate_source_coverage(store.view(), large, invocation=None)
            assert store.head() == before
        finally:
            context.close()


def test_relation_review_direct_refs_are_removed_from_retrieval_scope():
    from types import SimpleNamespace
    from edara.agent.research_context import evidence_relation_direct_refs
    from edara.agent.research_evidence_contracts import build_research_artifact_collection

    fields = {
        "atom_set_sha256": "a" * 64,
        "evidence_plan_sha256": "b" * 64,
        "statement_index_sha256": "c" * 64,
    }
    statement_item = "d" * 64
    statement_index = build_research_artifact_collection(
        collection_kind="evidence_statements",
        source_sha256="e" * 64,
        items=[statement_item],
    )
    view = SimpleNamespace(
        get=lambda collection, key: {
            "invocation": {
                "capability_id": "evidence.relation.review",
                "inputs": fields,
            }
        },
        reference=lambda collection, key: SimpleNamespace(sha256=key),
        read_object=lambda _: statement_index,
    )
    assert evidence_relation_direct_refs(
        view, role="scientific_reviewer", invocation_id="invocation",
    ) == set(fields.values()) | {statement_item}


def create(path, *, reopen=False):
    codecs = { (c.kind,c.schema):c for c in (*f.CODECS,CAPSULE_V2_CODEC)}
    kwargs=dict(codecs=tuple(codecs.values()),validators=f.VALIDATORS | {
        'native_context':validate_native_context_transition})
    if reopen:return AgentStateStoreV2.open(path,writable=True,**kwargs)
    return AgentStateStoreV2.create(path,**kwargs,source_manifest={'fixture':'T5 native source scopes'})


def test_native_research_sources_enter_captured_policy_request(tmp_path):
    with create(tmp_path/'run') as store:
        old_loop,policy,transport,reviewer,_ = f.setup(store,initialize=True)
        context=NativeResearchContext(encoder=None,chunk_spans=spans,mode='lexical_baseline')
        loop=NativeResearchLoop(store,registry=old_loop.registry,model_ports=(reviewer.model,),research_context=context)
        policy.context_factory=context
        reviewer.model.context_factory=context
        try:
            for _ in range(10):
                loop.step(created_at=f.NOW,policy_model=policy)
                if transport.sends:break
            assert transport.sends
            contexts=[store.read_object(ref) for _,ref in store.view().references('contexts')]
            capsule=next(c for c in contexts if c['role']=='policy')
            assert capsule['schema_version']=='edara.agent-context-capsule/v4'
            assert capsule['source_refs'] and capsule['required_ids']
            assert capsule['research_scope']==read_task_root(store.view())['task_id']
            assert json.loads(capsule['messages'][1]['content'])['sources']
            assert store.verify()['verdict']=='passed'
        finally:context.close()


def test_source_labels_cannot_grant_native_reviewer_access(tmp_path):
    with create(tmp_path/'run') as store:
        old_loop,policy,_,reviewer,_=f.setup(store,initialize=True)
        context=NativeResearchContext(encoder=None,chunk_spans=spans,mode='lexical_baseline')
        loop=NativeResearchLoop(store,registry=old_loop.registry,model_ports=(reviewer.model,),research_context=context)
        policy.context_factory=context
        reviewer.model.context_factory=context
        try:
            from edara.agent.evidence_state import read_evidence
            while not read_evidence(store.view()):
                assert loop.step(created_at=f.NOW,policy_model=policy)['status']=='running'
        finally:context.close()

        view=store.view();catalog=material_catalog(view)
        ref=next(ref for ref,_,roles in catalog.values() if 'scientific_reviewer' not in roles
                 and list(text_fields(view.read_object(ref))))
        field,text=next(text_fields(view.read_object(ref)))
        item=build_memory_item(source_ref=ref,text_field=field,source_text=text,start=0,end=len(text),
            roles=['scientific_reviewer'],research_scope=read_task_root(view)['task_id'])
        with pytest.raises(StateStoreError,match='permissions|validity'):
            native_source_text(view,item,catalog=catalog)
        sources=DerivedMemorySources()
        try:
            sources.synchronize(view,chunk_spans=spans)
            index=ResearchMemoryIndex.from_sources(view,sources,role='scientific_reviewer',
                research_scope=read_task_root(view)['task_id'],encoder=None,mode='lexical_baseline',
                source_sha256s=set(sources.catalog()))
            assert ref.sha256 not in {row[0]['source_ref']['sha256'] for row in index.items.values()}
        finally:sources.close()
        try:
            assert loop.run(clock=lambda:f.NOW,policy_model=policy)['status']=='completed'
            assert store.verify()['verdict']=='passed'
        finally:context.close()


def test_native_memory_retirement_preserves_historical_sources(tmp_path):
    import evidence_fixture as e
    from edara.agent.evidence_state import read_evidence
    with e.open_store(tmp_path/'run',create=True) as store:
        registry,reviewer,_=e.setup(store,initialize=True)
        e.execute(store,*e.until_review(store,registry,reviewer),reviewer)
        e.second_branch(store,registry,reviewer)
        before=store.head()
        e.retire_first_branch(store,registry,reviewer)
        scope=read_task_root(store.view())['task_id']
        def source_ids(view):
            sources=DerivedMemorySources()
            try:
                sources.synchronize(view,chunk_spans=spans)
                index=ResearchMemoryIndex.from_sources(view,sources,role='proposer',research_scope=scope,
                    encoder=None,mode='lexical_baseline',source_sha256s=set(sources.catalog()))
                return set(index.ids)
            finally:sources.close()
        old_ids=source_ids(store.view(before))
        current_ids=source_ids(store.view())
        assert old_ids-current_ids and old_ids & current_ids
        assert source_ids(store.view(before))==old_ids
        assert old_ids-source_ids(store.view())
        assert read_evidence(store.view())
        assert not store.view().references('memories')
        assert store.verify()['verdict']=='passed'


def test_native_context_cannot_omit_required_sources(tmp_path):
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.store_v2 import digest
    with create(tmp_path/'run') as store:
        _,_,_,_,_=f.setup(store,initialize=True)
        context=NativeResearchContext(encoder=None,chunk_spans=spans,mode='lexical_baseline')
        try:
            context.synchronize(store)
            capsule=context(store.view(),role='policy',system='Review the original topic.',prompt='topic',identity=f.POLICY_IDENTITY)
            capsule['source_refs']=[];capsule['required_ids']=[];capsule['fragments']=[]
            content=json.loads(capsule['messages'][1]['content']);content['sources']=[]
            from edara.agent.store_v2 import canonical_bytes
            capsule['messages'][1]['content']=canonical_bytes(content).decode()
            capsule['capsule_sha256']=digest({k:v for k,v in capsule.items() if k!='capsule_sha256'})
            with pytest.raises(StateStoreError,match='mandatory|complete required'):
                ModelCallJournal(store).prepare('policy:forged-empty',capsule,parameters=policy_parameters())
        finally:context.close()


def policy_parameters():
    return {'max_tokens':128,'temperature':0,'json_mode':True,'request_options':{},'response_format_json':True}


def test_native_context_rejects_partial_mandatory_source_before_send(tmp_path):
    from edara.agent.call_journal import ModelCallJournal

    with create(tmp_path/'run') as store:
        f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=lambda text: [(0, 1)], mode='lexical_baseline')
        try:
            context.synchronize(store)
            capsule = context(store.view(), role='policy', system='Review the topic.',
                              prompt='topic', identity=f.POLICY_IDENTITY)
            assert capsule['required_ids'] and capsule['source_refs']
            before = store.head()
            with pytest.raises(StateStoreError, match='omits mandatory source text'):
                ModelCallJournal(store).prepare('policy:partial-source', capsule, parameters=policy_parameters())
            assert store.head() == before
            assert not store.view().references('model_calls')
        finally:
            context.close()


@pytest.mark.parametrize('omitted', [False, True])
def test_native_context_checks_scope_of_selected_and_omitted_fragments(tmp_path, monkeypatch, omitted):
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.store_v2 import digest
    from edara.agent.research_memory import SOURCE_COLUMNS
    from edara.agent.research_context import request_token_upper_bound
    import edara.agent.research_context as module
    from edara.agent.store_v2 import canonical_bytes

    with create(tmp_path/'run') as store:
        f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        try:
            context.synchronize(store)
            capsule = context(store.view(), role='policy', system='Review the topic.',
                              prompt='topic', identity=f.POLICY_IDENTITY)
            if omitted:
                capsule['omitted_fragments'] = capsule['fragments']
                capsule['omitted_ids'] = [item['memory_id'] for item in capsule['fragments']]
                capsule['fragments'], capsule['source_refs'], capsule['required_ids'] = [], [], []
                content = json.loads(capsule['messages'][1]['content'])
                content['sources'] = []
                capsule['messages'][1]['content'] = canonical_bytes(content).decode()
                capsule['token_count'] = request_token_upper_bound(capsule['messages'])
                capsule['retrieval_token_count'] = request_token_upper_bound([dict(role='user', content=canonical_bytes(
                    dict(source_columns=SOURCE_COLUMNS, sources=[])).decode())])
                capsule['capsule_sha256'] = digest({k:v for k,v in capsule.items() if k != 'capsule_sha256'})
            monkeypatch.setattr(module, 'context_sources', lambda *args, **kwargs: (set(), set()))
            before = store.head()
            with pytest.raises(StateStoreError, match='current action source scope'):
                ModelCallJournal(store).prepare('policy:wrong-scope', capsule, parameters=policy_parameters())
            assert store.head() == before
        finally:
            context.close()


def resume_context_run(path):
    with create(path,reopen=True) as store:
        old,policy,_,reviewer,transport=f.setup(store)
        context=NativeResearchContext(encoder=None,chunk_spans=spans,mode='lexical_baseline')
        loop=NativeResearchLoop(store,registry=old.registry,model_ports=(reviewer.model,),research_context=context)
        policy.context_factory=context
        def reject_new_review_context(*args,**kwargs):
            raise AssertionError('Saved Reviewer response must not rebuild its original context.')
        reviewer.model.context_factory=reject_new_review_context
        try:
            status=loop.run(clock=lambda:f.NOW,policy_model=policy)
            from edara.agent.model_budget_state import model_budget_usage
            return {'status':status['status'],'reviewer_sends':transport.sends,
                    'usage':model_budget_usage(store.view()),'audit':store.verify()['verdict']}
        finally:context.close()


def test_large_equivalent_json_request_uses_lossless_structured_compaction():
    from edara.agent.research_context import request_token_upper_bound

    state_ref = StateRef('run-fixture', 1, 'a' * 64)
    query = MemoryQuery(
        state_ref=state_ref,
        role='proposer',
        research_scope='scope-fixture',
        text='large proposal revision',
    )
    result = MemoryResult(query, 'a' * 64, (), 'lexical_baseline')
    document = {
        'operation': 'revise',
        'instruction': 'Preserve every scientific field.',
        'payload': {
            'experiment': {
                'claim': ('bounded mechanism "quoted" evidence\n' * 300),
                'limitations': ['no deployment claim\n' * 40],
            },
        },
    }
    # Equivalent JSON with noncanonical whitespace. The old exact-string
    # check refused to compact this form even though every field is intact.
    request_prompt = json.dumps(document, ensure_ascii=False, indent=4)
    normal_body = {
        'query': request_prompt,
        'sources': [],
        'source_columns': ['source_index', 'source_group', 'field', 'text', 'required'],
    }
    structured_body = {
        'query': document,
        'sources': [],
        'source_columns': ['source_index', 'source_group', 'field', 'text', 'required'],
    }
    from edara.agent.store_v2 import canonical_bytes
    normal_tokens = request_token_upper_bound([
        {'role': 'system', 'content': 'Review the proposal.'},
        {'role': 'user', 'content': canonical_bytes(normal_body).decode()},
    ])
    structured_tokens = request_token_upper_bound([
        {'role': 'system', 'content': 'Review the proposal.'},
        {'role': 'user', 'content': canonical_json_bytes(structured_body).decode().strip()},
    ])
    assert structured_tokens < normal_tokens
    capsule = build_context_capsule(
        result,
        instructions='Review the proposal.',
        model_identity={'adapter_id': 'fixture', 'model_id': 'fixture'},
        count_tokens=request_token_upper_bound,
        tokenizer_identity={'algorithm': 'utf8-bytes-plus-framing/v1'},
        request_token_limit=(structured_tokens + normal_tokens) // 2,
        request_prompt=request_prompt,
        compact_request=True,
    )
    assert capsule['schema_version'] == 'edara.agent-context-capsule/v3'
    assert json.loads(context_query(capsule)) == document


def test_query_planning_does_not_expand_indirect_evidence_into_context(monkeypatch):
    from edara.agent import evidence_state, research_context

    topic = ObjectRef('run-fixture', 'research_artifact', 'edara.research-topic-input/v3', '1' * 64, 10)
    parent = ObjectRef('run-fixture', 'research_artifact', 'edara.literature-query-plan/v2', '2' * 64, 10)
    atom_set = ObjectRef('run-fixture', 'research_artifact', 'edara.technical-atom-set/v3', '3' * 64, 10)
    statement = ObjectRef('run-fixture', 'research_artifact', 'edara.evidence-statement/v1', '4' * 64, 10)
    invocation_id = 'skill-invocation-query-plan'
    values = {
        parent.sha256: {'schema_version': 'edara.literature-query-plan/v2', 'atom_set_sha256': atom_set.sha256,
                        'statement_sha256': statement.sha256},
        atom_set.sha256: {'schema_version': 'edara.technical-atom-set/v3', 'atoms': []},
        statement.sha256: {'schema_version': 'edara.evidence-statement/v1', 'statement': 'indirect'},
    }

    class View:
        def get(self, collection, key):
            if collection == 'skill_invocations' and key == invocation_id:
                return {'invocation': {
                    'capability_id': 'literature.query.plan',
                    'inputs': {'parent_plan_sha256': parent.sha256},
                }}
            return None

        def references(self, collection):
            if collection == 'inputs':
                return [('topic', topic)]
            if collection == 'research_artifacts':
                return [(ref.sha256, ref) for ref in (parent, atom_set, statement)]
            return []

        def read_object(self, ref):
            return values[ref.sha256]

    monkeypatch.setattr(research_context, 'material_catalog', lambda view: {
        topic.sha256: (topic, 'active', ('policy', 'proposer', 'scientific_reviewer')),
        parent.sha256: (parent, 'active', ('policy', 'proposer', 'scientific_reviewer')),
        atom_set.sha256: (atom_set, 'active', ('policy', 'proposer', 'scientific_reviewer')),
        statement.sha256: (statement, 'active', ('policy', 'proposer', 'scientific_reviewer')),
    })
    monkeypatch.setattr(research_context, 'bound_model_input', lambda *args, **kwargs: None)
    monkeypatch.setattr(evidence_state, 'read_evidence', lambda view: [])

    allowed, required = research_context.context_sources(
        View(), role='proposer', invocation_id=invocation_id
    )
    assert required == {topic.sha256}
    assert atom_set.sha256 not in required
    assert statement.sha256 not in required
    assert atom_set.sha256 in allowed


def test_evidence_query_direct_inputs_are_not_duplicated_in_retrieval(tmp_path):
    import evidence_fixture as e
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.research_context import evidence_query_input
    from edara.agent.research_evidence_contracts import validate_atom_focus_portfolio, validate_technical_atom_set
    from edara.agent.research_context import validate_native_context_transition

    codecs = { (c.kind, c.schema): c for c in (*e.CODECS, CAPSULE_V2_CODEC, CAPSULE_V4_CODEC) }
    validators = e.VALIDATORS | {
        'native_context': validate_native_context_transition,
    }
    with e.AgentStateStoreV2.create(tmp_path / 'run', codecs=tuple(codecs.values()), validators=validators,
                                    source_manifest={'fixture': 'source-bound evidence query context'} ) as store:
        registry, reviewer, _ = e.setup(store, initialize=True)
        for _ in range(40):
            skill, call, prepared = e.next_invocation(store, registry)
            if call['capability_id'] == 'evidence.query.plan':
                break
            e.execute(store, skill, call, prepared, reviewer)
        else:
            raise AssertionError('Synthetic prefix did not prepare an evidence query.')
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        context.bind_execution(call['invocation_id'])
        try:
            context.synchronize(store)
            binding = evidence_query_input(store.view(), role='proposer', invocation_id=call['invocation_id'])
            assert binding is not None
            refs, messages = binding
            from edara.agent.research_context import context_sources
            allowed, required_shas = context_sources(store.view(), role='proposer', invocation_id=call['invocation_id'])
            assert required_shas.isdisjoint({ref.sha256 for ref in refs})
            assert messages['system'] and messages['prompt']
            assert validate_atom_focus_portfolio(store.read_object(refs[1]))['atom_set_sha256'] == refs[0].sha256
            assert validate_technical_atom_set(store.read_object(refs[0]))['schema_version'].startswith('edara.technical-atom-set/')
            identity = read_model_authorization(store.view())['roles']['proposer']['identity']
            capsule = context(store.view(), role='proposer', **messages, identity=identity)
            model_call = ModelCallJournal(store).prepare(
                call['invocation_id'] + ':model:proposer:0', capsule,
                parameters={'max_tokens': 20, 'temperature': 0, 'json_mode': True,
                            'request_options': {}, 'response_format_json': True})
            assert ModelCallJournal(store).record(model_call)['phase'] == 'prepared'
        finally:
            context.close()


def test_evidence_statement_direct_inputs_are_not_duplicated_in_retrieval(tmp_path):
    import evidence_fixture as e
    from edara.agent.research_context import (
        context_sources,
        evidence_statement_direct_refs,
    )

    codecs = {(c.kind, c.schema): c for c in (*e.CODECS, CAPSULE_V2_CODEC, CAPSULE_V4_CODEC)}
    validators = e.VALIDATORS | {
        'native_context': validate_native_context_transition,
    }
    with AgentStateStoreV2.create(
        tmp_path / 'run',
        codecs=tuple(codecs.values()),
        validators=validators,
        source_manifest={'fixture': 'source-bound evidence statement context'},
    ) as store:
        registry, reviewer, _ = e.setup(store, initialize=True)
        for _ in range(80):
            skill, call, prepared = e.next_invocation(store, registry)
            if call['capability_id'] == 'evidence.statement.extract':
                break
            e.execute(store, skill, call, prepared, reviewer)
        else:
            raise AssertionError('Synthetic prefix did not prepare evidence statement extraction.')

        direct_refs = evidence_statement_direct_refs(
            store.view(), role='proposer', invocation_id=call['invocation_id']
        )
        assert len(direct_refs) == 2
        allowed, required = context_sources(
            store.view(), role='proposer', invocation_id=call['invocation_id']
        )
        assert required.isdisjoint(direct_refs)
        assert allowed.isdisjoint(direct_refs)

        context = NativeResearchContext(
            encoder=None,
            chunk_spans=lambda text: [(0, min(len(text), 100))],
            mode='lexical_baseline',
        )
        context.bind_execution(call['invocation_id'])
        try:
            context.synchronize(store)
            index = ResearchMemoryIndex.from_sources(
                store.view(), context.sources,
                role='proposer',
                research_scope=read_task_root(store.view())['task_id'],
                encoder=None,
                mode='lexical_baseline',
                source_sha256s=allowed,
            )
            try:
                required_ids = [
                    key
                    for key in index.ids
                    if index.items[key][0]['source_ref']['sha256'] in required
                ]
            finally:
                index.close()
            assert len(required_ids) <= 80
        finally:
            context.close()


def test_recovery_reuses_captured_native_context_in_new_process(tmp_path):
    from pathlib import Path
    import subprocess,sys
    from edara.agent.model_budget_state import model_budget_usage
    root=tmp_path/'run'
    with create(root) as store:
        old,policy,_,reviewer,transport=f.setup(store,initialize=True)
        context=NativeResearchContext(encoder=None,chunk_spans=spans,mode='lexical_baseline')
        loop=NativeResearchLoop(store,registry=old.registry,model_ports=(reviewer.model,),research_context=context)
        policy.context_factory=context;reviewer.model.context_factory=context
        transport.interrupt=True
        try:
            with pytest.raises(InterruptedError):loop.run(clock=lambda:f.NOW,policy_model=policy)
            usage=model_budget_usage(store.view())
            original=[ref.as_dict() for _,ref in store.view().references('contexts')
                      if store.read_object(ref)['role']=='scientific_reviewer']
        finally:context.close()
    index = root/'control'/'agent'/'v2'/'indexes'/'research.sqlite3'
    assert index.is_file()
    index.unlink()
    script='import sys,json;sys.path.insert(0,sys.argv[1]);from test_agent_research_context import resume_context_run;print(json.dumps(resume_context_run(sys.argv[2])))'
    process=subprocess.run([sys.executable,'-c',script,str(Path(__file__).parent),str(root)],capture_output=True,text=True,check=True)
    result=json.loads(process.stdout)
    assert result['status']=='completed' and result['reviewer_sends']==0 and result['audit']=='passed'
    assert result['usage']['scientific_reviewer']==usage['scientific_reviewer']
    with create(root,reopen=True) as store:
        assert original==[ref.as_dict() for _,ref in store.view().references('contexts')
                          if store.read_object(ref)['role']=='scientific_reviewer']


def test_local_bge_native_context_with_explicit_resource(tmp_path):
    import os,hashlib,html
    from pathlib import Path
    resource=os.environ.get('EDARA_TEST_BGE_RESOURCE')
    if not resource:pytest.skip('Explicit prepared local BGE resource required; no automatic download.')
    from edara.agent.local_embedding import LocalBGEEncoder
    encoder=LocalBGEEncoder(Path(resource))
    context=NativeResearchContext(encoder=encoder,chunk_spans=encoder.chunk_spans)
    with create(tmp_path/'run') as store:
        old,policy,_,reviewer,transport=f.setup(store,initialize=True)
        loop=NativeResearchLoop(store,registry=old.registry,model_ports=(reviewer.model,),research_context=context)
        policy.context_factory=context;reviewer.model.context_factory=context
        try:
            result=loop.run(clock=lambda:f.NOW,policy_model=policy)
            assert result['status']=='completed',result
            capsules=[store.read_object(ref) for _,ref in store.view().references('contexts')]
            assert capsules and all(c['retrieval_mode']=='hybrid' for c in capsules)
            assert all(c['source_refs'] and c['required_ids'] for c in capsules)
            assert transport.sends==1
            report={'schema_version':'edara.native-memory-offline-example/v1',
                'scope':'Synthetic Skills and fake providers with real local BGE; not live science.',
                'verdict':store.verify()['verdict'],'state_ref':store.head().as_dict(),
                'model_identity':dict(encoder.identity),'capsules':capsules,'status':result,
                'source_sha256':{str(p.relative_to(Path(__file__).parents[1])).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in [Path(__file__),*(Path(__file__).parents[1]/'src/edara/agent').glob('*memory*.py'),
                              Path(__file__).parents[1]/'src/edara/agent/research_context.py']}}
            target=os.environ.get('EDARA_T5_REPORT_DIR')
            if target:
                out=Path(target).resolve()
                assert not out.is_relative_to(Path(__file__).parents[1])
                out.mkdir(parents=True,exist_ok=True)
                text=json.dumps(report,ensure_ascii=False,indent=2)
                (out/'native-memory.json').write_bytes(text.encode())
                (out/'native-memory.html').write_text('<!doctype html><meta charset="utf-8"><title>原生研究记忆离线示例</title>'
                    '<style>body{max-width:1100px;margin:40px auto;font:16px system-ui}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>'
                    '<h1>原生研究记忆离线示例</h1><p>合成研究材料、fake provider 与实际本地 BGE；不代表真实科研通过。</p><pre>'
                    +html.escape(text)+'</pre>',encoding='utf8')
        finally:context.close()
