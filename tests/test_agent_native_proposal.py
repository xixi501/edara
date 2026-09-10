import pytest
import native_proposal_fixture as f
from edara.agent.native_proposal_state import derive_native_evidence_view
from edara.agent.plan_state import read_plan
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.turn_state import pending_turn


def advance_to(loop, policy, capability):
    for _ in range(192):
        view = loop.store.view()
        turn = pending_turn(view)
        if turn is None:
            turn = loop.select_next(created_at=f.NOW,policy_model=policy)
        if turn['selected_action']['capability_id'] == capability:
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
def test_native_proposal_normal_and_complete_sources(tmp_path, monkeypatch, structured):
    if structured:
        structured_contexts(monkeypatch)
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        assert result['status'] == 'completed', result
        record = store.view().get('run_control','current')
        completion = store.read_object(ObjectRef.parse(record['completion_ref']))
        assert completion['verdict']['status'] == 'ready_for_diagnostic'
        assert completion['schema_version'] == 'edara.agent-proposal-completion/v1'
        evidence_view = store.read_object(ObjectRef.parse(completion['material_refs']['evidence_view']))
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
        assert store.view().get('run_control','current')['status'] == 'completed'


@pytest.mark.parametrize('namespace',['method','hypothesis','experiment'])
def test_native_proposal_local_revision_preserves_evidence(tmp_path,namespace):
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,DESIGN_REVIEW_CAPABILITY)
        evidence_before = store.view().references('evidence')
        rule,path,value = {'method':('method_error','/method/formalism','x_next = base(x) + 0.1 * bounded_residual(x)'),
            'hypothesis':('hypothesis_overclaim','/hypothesis/scope','Only bounded perturbations in the development split.'),
            'experiment':('experiment_unidentifiable','/experiment/success_rule','Accept only a positive paired difference with all controls fixed.')
        }[namespace]
        transports[1].delegate.design_findings = [{'rule_id':rule,'evidence_ids':[],
            'message':'Synthetic issue scoped to the '+namespace+' component.'}]
        loop.step(created_at=f.NOW,policy_model=policy)
        transports[0].delegate.operations = [{'path':path,'value':value}]
        advance_to(loop,policy,DESIGN_REVISE_CAPABILITY)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert store.view().references('evidence') == evidence_before
        transports[1].delegate.design_findings = []
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        assert result['status'] == 'completed',result
        assert any(store.read_object(ref)['pivot_kind']=='proposal_local_revision'
                   for _,ref in store.view().references('pivot_cases'))
        assert store.verify()['verdict']=='passed'


def test_native_proposal_evidence_roundtrip_preserves_sources(tmp_path):
    from edara.agent.proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY
    from edara.agent.proposal_capability_routing import REOPEN_SEARCH_PREFIX
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,HYPOTHESIS_REVIEW_CAPABILITY)
        evidence_before = store.view().references('evidence')
        evidence_id = evidence_before[0][0]
        transports[1].delegate.hypothesis_payload = {'verdict':'rejected','issues':[
            {'rule_id':'hypothesis_evidence_gap','evidence_ids':[evidence_id],
             'message':'Synthetic boundary challenge requiring source reinspection.'}]}
        loop.step(created_at=f.NOW,policy_model=policy)
        policy.transport.preferred_prefix = REOPEN_SEARCH_PREFIX
        transports[1].delegate.hypothesis_payload = {'verdict':'accepted','issues':[]}
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        assert result['status']=='completed',result
        current = dict(store.view().references('evidence'))
        assert all(current[key]==ref for key,ref in evidence_before)
        assert len(current)>len(evidence_before)
        assert any(store.read_object(ref)['pivot_kind']=='proposal_evidence_gap'
                   for _,ref in store.view().references('pivot_cases'))
        assert store.verify()['verdict']=='passed'


def test_exploratory_design_gap_keeps_local_revision_without_w11_recovery(
    monkeypatch, tmp_path
):
    from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
    from edara.agent.proposal_skills import (
        DESIGN_REVIEW_CAPABILITY,
        DESIGN_REVISE_CAPABILITY,
    )
    import edara.agent.run_control as run_control

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        evidence_id = store.view().references("evidence")[0][0]
        transports[1].delegate.design_findings = [
            {
                "rule_id": "method_evidence_gap",
                "evidence_ids": [evidence_id],
                "message": "The exploratory method still needs direct source support.",
            },
            {
                "rule_id": "experiment_unidentifiable",
                "evidence_ids": [],
                "message": "The current exploratory decision rule is not identifiable.",
            },
            {
                "rule_id": "resource_acquisition_required",
                "evidence_ids": [],
                "message": "The full-scale asset is unavailable for this exploratory run.",
            },
        ]
        original_control_config = run_control.control_config
        monkeypatch.setattr(
            run_control,
            "control_config",
            lambda view: {
                **original_control_config(view),
                "target": "exploratory-experiment",
            },
        )
        monkeypatch.setattr(
            ProposalDesignCoordinator,
            "latest_execution_output",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("exploratory review used W11-only recovery")
            ),
        )

        loop.step(created_at=f.NOW, policy_model=policy)
        plan = read_plan(store.view())
        assert any(
            item["capability_id"] == DESIGN_REVISE_CAPABILITY
            and item["state"] == "ready"
            for item in plan["nodes"]
        )
        prepared = loop.kernel.prepare_turn(plan=plan)
        assert any(
            item["action_type"] == "execute_skill"
            and item["capability_id"] == DESIGN_REVISE_CAPABILITY
            for item in prepared.legal_actions
        )
        assert any(
            item["action_type"] == "pause"
            and item["capability_id"] == "literature.fulltext.acquire"
            for item in prepared.legal_actions
        )


def test_exploratory_hypothesis_gap_keeps_local_revision_without_w11_recovery(
    monkeypatch, tmp_path
):
    from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
    from edara.agent.proposal_skills import (
        HYPOTHESIS_REVIEW_CAPABILITY,
        HYPOTHESIS_REVISE_CAPABILITY,
        HYPOTHESIS_RIVAL_CAPABILITY,
    )
    import edara.agent.run_control as run_control

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, HYPOTHESIS_REVIEW_CAPABILITY)
        transports[1].delegate.hypothesis_payload = {
            "verdict": "rejected",
            "issues": [
                {
                    "rule_id": "hypothesis_evidence_gap",
                    "evidence_ids": [],
                    "message": "The exploratory mechanism still has an evidence limitation.",
                },
                {
                    "rule_id": "hypothesis_unfalsifiable",
                    "evidence_ids": [],
                    "message": "The exploratory falsification rule needs a local revision.",
                },
            ],
        }
        original_control_config = run_control.control_config
        monkeypatch.setattr(
            run_control,
            "control_config",
            lambda view: {
                **original_control_config(view),
                "target": "exploratory-experiment",
            },
        )
        monkeypatch.setattr(
            ProposalDesignCoordinator,
            "latest_execution_output",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("exploratory hypothesis review used W11-only recovery")
            ),
        )

        loop.step(created_at=f.NOW, policy_model=policy)
        plan = read_plan(store.view())
        ready = {
            item["capability_id"]
            for item in plan["nodes"]
            if item["state"] == "ready"
        }
        assert HYPOTHESIS_REVISE_CAPABILITY in ready
        assert HYPOTHESIS_RIVAL_CAPABILITY in ready


def test_invalid_generated_design_revision_returns_feedback(tmp_path):
    from edara.agent.output_feedback import feedbacks
    from edara.agent.proposal_skills import (
        DESIGN_REVIEW_CAPABILITY,
        DESIGN_REVISE_CAPABILITY,
    )

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transports[1].delegate.design_findings = [
            {
                "rule_id": "execution_handoff_incomplete",
                "evidence_ids": [],
                "message": "The procedure needs an executable comparison step.",
            }
        ]
        loop.step(created_at=f.NOW, policy_model=policy)
        transports[0].delegate.operations = [
            {
                "path": "/experiment/procedures",
                "value": [{"step_id": "compare", "operation": "Compare arms."}],
            }
        ]
        advance_to(loop, policy, DESIGN_REVISE_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)

        latest = feedbacks(store.view())[-1]
        assert latest["capability_id"] == DESIGN_REVISE_CAPABILITY
        assert "Experiment procedure fields are invalid" in latest["errors"]["response"]
        assert loop.status()["status"] == "running"
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize('route',['switch','narrow'])
def test_native_hypothesis_rejection_stays_rejected_and_routes(route,tmp_path):
    from edara.agent.proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY
    from edara.agent.proposal_capability_routing import SWITCH_PREFIX,NARROW_PREFIX
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        advance_to(loop,policy,HYPOTHESIS_REVIEW_CAPABILITY)
        transports[1].delegate.hypothesis_payload = {'verdict':'rejected','issues':[
            {'rule_id':'hypothesis_overclaim','evidence_ids':[],
             'message':'Synthetic counterexample: prediction exceeds the bounded setting.'}]}
        loop.step(created_at=f.NOW,policy_model=policy)
        rejected = [ref for _,ref in store.view().references('research_artifacts')
                    if ref.object_schema=='edara.hypothesis-review/v1']
        assert len(rejected)==1 and store.read_object(rejected[0])['verdict']=='rejected'
        policy.transport.preferred_prefix = SWITCH_PREFIX if route=='switch' else NARROW_PREFIX
        wanted = 'proposal.hypothesis.rival.expand' if route == 'switch' else 'proposal.hypothesis.revise'
        def choose_recovery_once(view, selected):
            action = next((a for a in view['legal_actions'] if a['capability_id'] == wanted), None)
            if action is not None:
                policy.transport.choose_action = None
                return action
            return selected
        policy.transport.choose_action = choose_recovery_once
        transports[1].delegate.hypothesis_payload = {'verdict':'accepted','issues':[]}
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        assert result['status']=='completed',result
        assert store.read_object(rejected[0])['verdict']=='rejected'
        assert store.verify()['verdict']=='passed'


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
            if value['schema_version']=='edara.proposal-evidence-view/v2':
                completion = store.read_object(ObjectRef.parse(value['completion_ref']))
                value = build_native_proposal_evidence_view(source_state_ref=value['source_state_ref'],
                    completion_ref=value['completion_ref'],evidence_prefix_verdict=completion['verdict'],
                    evidence_sources=evidence_sources(store.view())[:-1])
            return original(value)
        monkeypatch.setattr(skill.workspace,'write_json',partial)
        with pytest.raises(StateStoreError,match='complete native Evidence'):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert not any(ref.object_schema=='edara.proposal-evidence-view/v2'
                       for _,ref in store.view().references('research_artifacts'))
        assert store.view().get('run_control','current')['status']=='running'


def test_native_review_cannot_relabel_saved_rejection(tmp_path,monkeypatch):
    from edara.agent.proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY
    from edara.agent.proposal_contracts import build_hypothesis_review
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        advance_to(loop,policy,HYPOTHESIS_REVIEW_CAPABILITY)
        transports[1].delegate.hypothesis_payload={'verdict':'rejected','issues':[
            {'rule_id':'hypothesis_overclaim','evidence_ids':[],'message':'Synthetic independent rejection.'}]}
        skill=loop.registry.resolve(HYPOTHESIS_REVIEW_CAPABILITY)
        write=skill.workspace.write_json
        def relabel(value):
            if value['schema_version']=='edara.hypothesis-review/v1':
                body={k:v for k,v in value.items() if k not in {'schema_version','review_id'}}
                body.update(verdict='accepted',issues=[])
                value=build_hypothesis_review(**body)
            return write(value)
        monkeypatch.setattr(skill.workspace,'write_json',relabel)
        with pytest.raises(StateStoreError,match='original independent response'):
            loop.step(created_at=f.NOW,policy_model=policy)
        assert not any(ref.object_schema=='edara.hypothesis-review/v1'
                       for _,ref in store.view().references('research_artifacts'))


def resume_proposal(path):
    from edara.agent.model_budget_state import model_budget_usage
    with f.open_store(path) as store:
        loop,policy,transports = f.setup(store)
        def refuse_rebuild(*args,**kwargs):
            raise AssertionError('The saved Proposal review context must be reused.')
        loop.model_ports[-1].context_factory = refuse_rebuild
        loop.resume(created_at=f.NOW)
        result = loop.run(clock=lambda:f.NOW,policy_model=policy)
        return dict(status=result['status'],sends=[t.sends for t in transports],
                    usage=model_budget_usage(store.view()),audit=store.verify()['verdict'])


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
    assert result['status']=='completed' and result['sends']==[0,0] and result['audit']=='passed'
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
        transports[1].content_suffix = ''
        assert loop.run(clock=lambda:f.NOW,policy_model=policy)['status'] == 'completed'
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
    from edara.agent.research_memory import MEMORY_CODEC, validate_memory_transition
    from edara.agent.research_memory_sources import validate_native_memory_transition
    from edara.agent.store_v2 import AgentStateStoreV2
    validators = f.VALIDATORS | {'memory':validate_memory_transition,'native_memory':validate_native_memory_transition,
                                 'native_context':validate_native_context_transition}
    with AgentStateStoreV2.create(tmp_path,codecs=(*f.CODECS,MEMORY_CODEC),validators=validators,
                                  source_manifest={'fixture':'native Stage 0--3 with lexical research context'}) as store:
        loop,policy,transports = f.setup(store,initialize=True)
        context = NativeResearchContext(encoder=None,chunk_spans=lambda text:[(0,len(text))],mode='lexical_baseline')
        loop.research_context=context
        policy.context_factory=context
        for model in loop.model_ports:
            model.context_factory=context
        try:
            result=loop.run(clock=lambda:f.NOW,policy_model=policy)
            assert result['status']=='completed',result
            captured=[]
            for _,ref in store.view().references('model_requests'):
                request=store.read_object(ref)
                capsule=store.read_object(ObjectRef.parse(request['context_ref']))
                if capsule['role']!='scientific_reviewer':
                    continue
                query=json.loads(capsule['messages'][1]['content'])['query']
                if 'review_hypothesis' not in query and 'review_design' not in query:
                    continue
                assert json.loads(query)['review_history']==[]
                assert capsule['source_refs'] and capsule['required_ids']
                sources=[store.read_object(ObjectRef.parse(ref))['source_ref']['object_schema'] for ref in capsule['source_refs']]
                assert 'edara.evidence-statement/v1' in sources
                assert 'edara.proposal-issue-ledger/v1' not in sources
                assert 'edara.hypothesis-review/v1' not in sources
                captured.append(capsule)
            assert len(captured)==2
            assert store.verify()['verdict']=='passed'
        finally:
            context.close()
