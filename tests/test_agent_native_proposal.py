import pytest
import native_proposal_fixture as f
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.turn_state import pending_turn
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY


def advance_to(loop, policy, capability):
    for _ in range(192):
        view = loop.store.view()
        turn = pending_turn(view)
        if turn is None:
            if loop.research_context is not None and policy.pending_view() is None:
                loop.research_context.synchronize(loop.store)
            turn = loop.select_next(created_at=f.NOW,policy_model=policy)
        if (turn is not None and turn['selected_action']['capability_id'] == capability
                and turn['selected_action']['action_type'] == 'execute_skill'):
            return turn
        loop.step(created_at=f.NOW,policy_model=policy)
        assert loop.status()['status'] == 'running'
    raise AssertionError('Offline native scenario did not reach its requested capability.')


def structured_contexts(monkeypatch):
    import json
    from edara.agent.research_memory import CAPSULE_V3_SCHEMA, validate_context_capsule
    from edara.agent.store_v2 import digest
    from edara.agent.contracts import canonical_json_bytes
    original = f.context_factory
    def capture(view, **kwargs):
        capsule = original(view, **kwargs)
        try:
            document = json.loads(kwargs['prompt'])
        except ValueError:
            return capsule
        if not isinstance(document,dict) or canonical_json_bytes(document).decode().strip()!=kwargs['prompt']:
            return capsule
        body = json.loads(capsule['messages'][1]['content'])
        body['query'] = document
        capsule['messages'][1]['content'] = canonical_json_bytes(body).decode().strip()
        capsule['schema_version'] = CAPSULE_V3_SCHEMA
        capsule['token_count'] = sum((len(m['content'].encode())+3)//4 for m in capsule['messages'])
        capsule['capsule_sha256'] = digest({k:v for k,v in capsule.items() if k!='capsule_sha256'})
        return validate_context_capsule(capsule)
    monkeypatch.setattr(f,'context_factory',capture)


@pytest.mark.parametrize('structured',[False,True])
def test_native_joint_review_preserves_complete_sources_without_scientific_completion(tmp_path, monkeypatch, structured):
    if structured:
        structured_contexts(monkeypatch)
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert loop.status()['status'] == 'running'
        views = [ref for _,ref in store.view().references('research_artifacts')
                 if ref.object_schema == 'edara.proposal-evidence-view/v4']
        assert len(views) == 1
        evidence_view = store.read_object(views[0])
        assert len(evidence_view['evidence']) == 6
        assert {r['relation'] for r in evidence_view['evidence']} == {'supports','contradicts','bounds'}
        assert all('evidence_ref' in row for row in evidence_view['evidence'])
        assert 'source_snapshot_sha256' not in evidence_view
        assert all(t.sends > 0 for t in transports)
        if structured:
            assert any(ref.object_schema == 'edara.agent-context-capsule/v3'
                       for _,ref in store.view().references('contexts'))
        assert store.verify()['verdict'] == 'passed'
        head = store.head()
    with f.open_store(tmp_path) as store:
        assert store.head() == head
        assert store.view().get('run_control','current')['status'] == 'running'


def test_native_partial_evidence_view_is_rejected(tmp_path,monkeypatch):
    from edara.agent.proposal_skills import EVIDENCE_BIND_CAPABILITY
    from edara.agent.proposal_contracts import build_native_proposal_evidence_view
    from edara.agent.native_proposal_state import evidence_sources
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,_ = f.setup(store,initialize=True)
        advance_to(loop,policy,EVIDENCE_BIND_CAPABILITY)
        skill = loop.registry.resolve(EVIDENCE_BIND_CAPABILITY)
        original = skill.workspace.write_json
        def partial(value):
            if value['schema_version']=='edara.proposal-evidence-view/v4':
                completion = store.read_object(ObjectRef.parse(value['completion_ref']))
                value = build_native_proposal_evidence_view(source_state_ref=value['source_state_ref'],
                    completion_ref=value['completion_ref'],evidence_prefix_verdict=completion['verdict'],
                    evidence_sources=evidence_sources(store.view())[:-1])
            return original(value)
        monkeypatch.setattr(skill.workspace,'write_json',partial)
        with pytest.raises(StateStoreError,match='complete native Evidence'):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert not any(ref.object_schema=='edara.proposal-evidence-view/v4'
                       for _,ref in store.view().references('research_artifacts'))
        assert store.view().get('run_control','current')['status']=='running'


def test_native_joint_review_cannot_relabel_saved_rejection(tmp_path, monkeypatch):
    from edara.agent.proposal_contracts import build_proposal_issue_ledger
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transports[1].delegate.design_findings = [dict(rule_id='hypothesis_overclaim',
            evidence_ids=[], message='The independent review rejects the claimed scope.')]
        skill = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
        write = skill.workspace.write_json

        def relabel(value):
            if value['schema_version'] == 'edara.proposal-issue-ledger/v1':
                body = {k: v for k, v in value.items() if k not in {'schema_version', 'ledger_id'}}
                body['issues'] = []
                value = build_proposal_issue_ledger(**body)
            return write(value)
        monkeypatch.setattr(skill.workspace, 'write_json', relabel)
        with pytest.raises(StateStoreError, match='original independent response'):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert not any(ref.object_schema == 'edara.proposal-issue-ledger/v1'
                       for _, ref in store.view().references('research_artifacts'))


def resume_proposal(path):
    from edara.agent.model_budget_state import model_budget_usage
    with f.open_store(path) as store:
        loop,policy,transports = f.setup(store)
        def refuse_rebuild(*args,**kwargs):
            raise AssertionError('The saved Proposal review context must be reused.')
        loop.model_ports[-1].context_factory = refuse_rebuild
        loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW,policy_model=policy)
        return dict(status=loop.status()['status'],sends=[t.sends for t in transports],
                    usage=model_budget_usage(store.view()),audit=store.verify()['verdict'])


def test_joint_review_truncation_recovers_and_preserves_rejection(tmp_path, monkeypatch):
    import base64
    import json
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.context_management import pending_plans
    from edara.agent.output_feedback import feedbacks
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transport = transports[1]
        transport.delegate.design_findings = [dict(rule_id='hypothesis_overclaim',
            evidence_ids=[], message='The claimed scope exceeds the available evidence.')]
        save = transport.journal.save_response
        def truncate(call_id, raw, *, usage):
            envelope = json.loads(raw)
            response = json.loads(base64.b64decode(envelope['provider_response_base64']))
            response['choices'][0]['finish_reason'] = 'length'
            envelope['provider_response_base64'] = base64.b64encode(canonical_json_bytes(response)).decode()
            return save(call_id, canonical_json_bytes(envelope), usage=usage)
        monkeypatch.setattr(transport.journal, 'save_response', truncate)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert len(pending_plans(store.view())) == 1 and not feedbacks(store.view())
        monkeypatch.setattr(transport.journal, 'save_response', save)
        loop.step(created_at=f.NOW, policy_model=policy)
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert store.verify()['verdict'] == 'passed'
    result = resume_proposal(tmp_path)
    assert result['sends'] == [0, 0] and result['audit'] == 'passed'
    with f.open_store(tmp_path) as store:
        ledgers = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                   if ref.object_schema == 'edara.proposal-issue-ledger/v1']
        assert len(ledgers) == 1 and ledgers[0]['issues']
        assert 'claimed scope' in json.dumps(ledgers[0])
        assert not feedbacks(store.view()) and not pending_plans(store.view())


@pytest.mark.parametrize('structured',[False,True])
def test_native_proposal_response_recovery_new_process(tmp_path, monkeypatch, structured):
    if structured:
        structured_contexts(monkeypatch)
    import json,subprocess,sys
    from pathlib import Path
    from edara.agent.model_budget_state import model_budget_usage
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    root = tmp_path/'run'
    with f.open_store(root,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        evidence = store.view().references('evidence')
        transports[1].interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW,policy_model=policy)
        usage = model_budget_usage(store.view())
        calls = [(key,ref) for key,ref in store.view().references('model_calls')
                 if store.read_object(ref)['phase']=='received']
        assert len(calls)==1
        original_context = store.read_object(ObjectRef.parse(store.read_object(calls[0][1])['request_ref']))['context_ref']
        if structured:
            assert original_context['object_schema'] == 'edara.agent-context-capsule/v3'
    script = 'import sys,json;sys.path.insert(0,sys.argv[1]);from test_agent_native_proposal import resume_proposal;print(json.dumps(resume_proposal(sys.argv[2])))'
    process = subprocess.run([sys.executable,'-c',script,str(Path(__file__).parent),str(root)],
                             capture_output=True,text=True,check=True)
    result = json.loads(process.stdout)
    assert result['status']=='running' and result['sends']==[0,0] and result['audit']=='passed'
    for role in ('proposer','scientific_reviewer'):
        assert result['usage'][role]==usage[role]
    with f.open_store(root) as store:
        assert store.view().references('evidence')==evidence
        call = store.view().get('model_calls',calls[0][0])
        assert call['phase']=='committed'
        assert store.read_object(ObjectRef.parse(call['request_ref']))['context_ref']==original_context


def test_design_review_accepts_a_lone_trailing_markdown_fence(tmp_path):
    from edara.agent.output_feedback import feedbacks
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        transports[1].content_suffix = '\n```'
        loop.step(created_at=f.NOW,policy_model=policy)
        assert feedbacks(store.view()) == []
        assert loop.status()['status'] == 'running'
        assert store.verify()['verdict'] == 'passed'


def test_design_review_rejects_json_followed_by_markdown_commentary(tmp_path):
    from edara.agent.output_feedback import feedbacks
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        transports[1].content_suffix = '\n```review commentary'
        loop.step(created_at=f.NOW,policy_model=policy)
        assert len(feedbacks(store.view())) == 1
        assert loop.status()['status'] == 'running'
        assert store.verify()['verdict'] == 'passed'


def test_common_json_parser_does_not_discard_text_after_a_fence():
    import json
    from edara.llm.client import parse_json_response
    with pytest.raises(json.JSONDecodeError):
        parse_json_response('```json\n{"verdict":"accepted"}\n```\nignore this text')


def test_common_json_parser_accepts_an_incomplete_lone_trailing_fence():
    from edara.llm.client import parse_json_response
    payload, transforms = parse_json_response('{"verdict":"rejected","issues":[]}\n``')
    assert payload == {"verdict": "rejected", "issues": []}
    assert transforms == ("trailing_markdown_fence_removed",)


def test_native_proposal_uses_role_scoped_research_context(tmp_path):
    import json
    from edara.agent.research_context import NativeResearchContext, validate_native_context_transition
    from edara.agent.store_v2 import AgentStateStoreV2
    validators = f.VALIDATORS | {'native_context':validate_native_context_transition}
    with AgentStateStoreV2.create(tmp_path,codecs=f.CODECS,validators=validators,
                                  source_manifest={'fixture':'native Stage 0--3 with lexical research context'}) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        context = NativeResearchContext(encoder=None,chunk_spans=lambda text:[(0,len(text))],mode='lexical_baseline')
        loop.research_context=context
        policy.context_factory=context
        for model in loop.model_ports:
            model.context_factory=context
        try:
            advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
            loop.step(created_at=f.NOW,policy_model=policy)
            assert loop.status()['status']=='running'
            captured=[]
            for _,ref in store.view().references('model_requests'):
                request=store.read_object(ref)
                capsule=store.read_object(ObjectRef.parse(request['context_ref']))
                if capsule['role']!='scientific_reviewer':
                    continue
                query=json.loads(capsule['messages'][1]['content'])['query']
                if 'review_design' not in query:
                    continue
                assert json.loads(query)['review_history']==[]
                assert capsule['source_refs'] and capsule['required_ids']
                sources=[ref['object_schema'] for ref in capsule['source_refs']]
                # Proposal carries the complete evidence projection in its
                # direct model input; retrieval must not inject the same
                # statement/quote source a second time.
                assert 'edara.evidence-statement/v1' not in sources
                assert 'edara.proposal-issue-ledger/v1' not in sources
                assert 'edara.hypothesis-review/v1' not in sources
                captured.append(capsule)
            assert len(captured)==1
            assert store.verify()['verdict']=='passed'
        finally:
            context.close()
