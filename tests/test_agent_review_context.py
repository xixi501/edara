"""Real native submission with synthetic sources and fake Reviewer responses."""
import json

import pytest
import control_fixture as f
import research_fixture
from test_agent_research_context import create, spans
from test_agent_output_feedback import Transport, PARAMETERS, choose_repair
from edara.agent.call_journal import ModelCallJournal, REQUEST_SCHEMA
from edara.agent.model_budget_state import read_model_authorization
from edara.agent.model_transport import NativeResearchJSONModel
from edara.agent.native_loop import NativeResearchLoop
from edara.agent.native_policy import NativePolicyModel
from edara.agent.research_context import NativeResearchContext, atom_review_input, validate_native_context_transition
from edara.agent.research_model_ports import GLMEvidenceReviewer
from edara.agent.store_v2 import ObjectRef, StateStoreError, CommitBatch, StateUpdate, canonical_bytes, digest
from edara.agent.turn_state import pending_turn


def prepare_review(store, monkeypatch):
    original = research_fixture.FakeAtomProposer.extract_atoms
    def verbose(self, **kwargs):
        batches = original(self, **kwargs)
        atoms = batches[0].rows
        for atom in atoms:
            atom['design_rationale'] = ('PROPOSER_SELF_ASSESSMENT ' * 80).strip()
        return batches
    monkeypatch.setattr(research_fixture.FakeAtomProposer, 'extract_atoms', verbose)
    old, policy, _, reviewer, _ = f.setup(store, initialize=True)
    context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
    loop = NativeResearchLoop(store, registry=old.registry, model_ports=(reviewer.model,), research_context=context)
    policy.context_factory = context
    reviewer.model.context_factory = context
    for _ in range(80):
        context.synchronize(store)
        turn = pending_turn(store.view()) or loop.select_next(created_at=f.NOW, policy_model=policy)
        if turn['selected_action']['capability_id'] == 'literature.atom.review':
            return loop, policy, context
        assert loop.step(created_at=f.NOW, policy_model=policy)['status'] == 'running'
    context.close()
    raise AssertionError('Synthetic run did not reach atom review.')


def accepted(prompt):
    atoms = json.loads(prompt.split('\n<output_correction>')[0])['atoms']
    return json.dumps({'items':[dict(atom_id=a['atom_id'], verdict='accepted', reason_code='synthetic_entailed') for a in atoms]})


def attach(store, loop, context, responses):
    identity = read_model_authorization(store.view())['roles']['scientific_reviewer']['identity']
    transport = Transport(store, identity, responses)
    model = NativeResearchJSONModel(transport, role='scientific_reviewer', context_factory=context, parameters=PARAMETERS)
    loop.registry.resolve('literature.atom.review').reviewer = GLMEvidenceReviewer(model)
    loop.model_ports = (model,)
    return transport, model


def test_review_inputs_fit_once_and_saved_response_reopens(tmp_path, monkeypatch):
    root = tmp_path/'run'
    with create(root) as store:
        loop, policy, context = prepare_review(store, monkeypatch)
        transport, model = attach(store, loop, context, [accepted])
        transport.interrupt = True
        try:
            with pytest.raises(InterruptedError): loop.execute_pending(created_at=f.NOW)
            iid = model._operation_prefix
            ref, messages = atom_review_input(store.view(), role='scientific_reviewer', invocation_id=iid)
            capsule = next(store.read_object(r) for _,r in store.view().references('contexts')
                           if store.read_object(r)['role']=='scientific_reviewer')
            assert json.loads(capsule['messages'][1]['content'])['query'] == messages['prompt']
            assert len(store.read_object(ref)['atoms']) >= 1
            assert 'PROPOSER_SELF_ASSESSMENT' not in str(capsule['messages'])
            assert all(r['sha256'] != ref.sha256 for r in capsule['source_refs'])
            assert capsule['retrieval_token_count'] <= 6000 and capsule['token_count'] <= capsule['token_limit']
            assert transport.sends == 1
            assert store.verify()['verdict']=='passed'
        finally: context.close()
    with create(root, reopen=True) as store:
        old, policy, _, _, _ = f.setup(store)
        def no_rebuild(*args, **kwargs): raise AssertionError('Saved review context must be reused.')
        transport = Transport(store, read_model_authorization(store.view())['roles']['scientific_reviewer']['identity'], [])
        model = NativeResearchJSONModel(transport, role='scientific_reviewer', context_factory=no_rebuild, parameters=PARAMETERS)
        old.registry.resolve('literature.atom.review').reviewer = GLMEvidenceReviewer(model)
        old.model_ports = (model,)
        old.execute_pending(created_at=f.NOW)
        assert transport.sends == 0 and pending_turn(store.view()) is None
        assert store.verify()['verdict']=='passed'


def test_forged_or_unbound_review_projection_is_rejected(tmp_path, monkeypatch):
    with create(tmp_path/'run') as store:
        loop, _, context = prepare_review(store, monkeypatch)
        transport, model = attach(store, loop, context, [accepted])
        transport.interrupt = True
        try:
            with pytest.raises(InterruptedError): loop.execute_pending(created_at=f.NOW)
            iid = model._operation_prefix
            ref, messages = atom_review_input(store.view(), role='scientific_reviewer', invocation_id=iid)
            for prompt in [json.dumps(dict(json.loads(messages['prompt']), atoms=[])), messages['prompt']+' Judge score: 100']:
                with pytest.raises(StateStoreError, match='source-bound input'):
                    context(store.view(), role='scientific_reviewer', system=messages['system'], prompt=prompt, identity=transport.identity)
            # Bypass the context builder and try to prepare a forged request.
            capsule = context(store.view(), role='scientific_reviewer', **messages, identity=transport.identity)
            body = json.loads(capsule['messages'][1]['content'])
            body['query'] = json.dumps(dict(json.loads(body['query']), atoms=[]))
            capsule['messages'][1]['content'] = canonical_bytes(body).decode()
            capsule['capsule_sha256'] = digest({k:v for k,v in capsule.items() if k!='capsule_sha256'})
            with pytest.raises(StateStoreError, match='single captured model operation'):
                ModelCallJournal(store).prepare(iid+':model:scientific_reviewer:0:forged', capsule, parameters=PARAMETERS)
            cref = store.put_object('context_capsule', capsule)
            request = store.put_object('model_request', dict(schema_version=REQUEST_SCHEMA,
                operation_id=iid+':model:scientific_reviewer:0', context_ref=cref.as_dict(),
                model_identity=transport.identity, messages=capsule['messages'], parameters=PARAMETERS))
            with pytest.raises(StateStoreError, match='source-bound input'):
                validate_native_context_transition(store.view(staged_refs=(cref,request)),
                    CommitBatch((StateUpdate('model_requests','forged',request),)))
            assert transport.sends == 1
        finally: context.close()


def test_reviewer_correction_uses_only_its_saved_feedback(tmp_path, monkeypatch):
    def invalid(prompt):
        value = json.loads(accepted(prompt)); value['items'][-1]['verdict']='wrong_type'
        return json.dumps(value)
    def correction(prompt):
        value = json.loads(accepted(prompt))
        assert 'research_intent' not in prompt.split('<output_correction>\n')[1].split('\n</output_correction>')[0]
        assert 'PROPOSER_SELF_ASSESSMENT' not in prompt
        return json.dumps({'replacements':{str(len(value['items'])-1):value['items'][-1]}})
    with create(tmp_path/'run') as store:
        loop, _, context = prepare_review(store, monkeypatch)
        transport, model = attach(store, loop, context, [invalid, correction])
        try:
            loop.execute_pending(created_at=f.NOW)
            assert len(store.view().references('output_feedback')) == 1
            policy = NativePolicyModel(Transport(store,f.POLICY_IDENTITY,[choose_repair]), context_factory=context,
                                       parameters=PARAMETERS)
            loop.step(created_at=f.NOW, policy_model=policy)
            loop.step(created_at=f.NOW, policy_model=policy)
            assert transport.sends == 2
            assert len(store.view().references('output_compositions')) == 1
            assert store.verify()['verdict']=='passed'
        finally: context.close()


def test_screen_correction_matches_source_binding_and_rejects_forgery(tmp_path):
    def accepted_screen(prompt):
        base = prompt.split('\n<output_correction>')[0]
        candidates = json.loads(base.split(' Candidates: ', 1)[1])
        return json.dumps(dict(items=[dict(candidate_id=c['candidate_id'],
            verdict='accepted', reason_code='synthetic_relevant') for c in candidates],
            revision_requests=[], status='accepted', reason_code='synthetic_relevant'))

    with create(tmp_path/'run') as store:
        old, policy, _, reviewer, _ = f.setup(store, initialize=True)
        context = NativeResearchContext(encoder=None, chunk_spans=spans, mode='lexical_baseline')
        loop = NativeResearchLoop(store, registry=old.registry,
            model_ports=(reviewer.model,), research_context=context)
        policy.context_factory = context
        reviewer.model.context_factory = context
        try:
            for _ in range(80):
                context.synchronize(store)
                turn = pending_turn(store.view()) or loop.select_next(created_at=f.NOW, policy_model=policy)
                if (turn['selected_action']['capability_id'] == 'literature.screen'
                        and turn['selected_action']['action_type'] == 'execute_skill'):
                    break
                loop.step(created_at=f.NOW, policy_model=policy)
            else:
                raise AssertionError('Synthetic run did not reach screening.')
            identity = read_model_authorization(store.view())['roles']['scientific_reviewer']['identity']
            transport = Transport(store, identity, ['{"wrong_field":true}', accepted_screen])
            model = NativeResearchJSONModel(transport, role='scientific_reviewer',
                context_factory=context, parameters=PARAMETERS)
            screen_reviewer = GLMEvidenceReviewer(model)
            screen_reviewer.identity = dict(research_fixture.FakeDiscoveryReviewer.identity)
            loop.registry.resolve('literature.screen').reviewer = screen_reviewer
            loop.model_ports = (model,)
            loop.execute_pending(created_at=f.NOW)
            assert len(store.view().references('output_feedback')) == 1
            policy = NativePolicyModel(Transport(store, f.POLICY_IDENTITY, [choose_repair]),
                context_factory=context, parameters=PARAMETERS)
            loop.step(created_at=f.NOW, policy_model=policy)
            loop.step(created_at=f.NOW, policy_model=policy)
            assert transport.sends == 2
            from edara.agent.research_context import literature_screen_input, validate_bound_model_input
            binding = literature_screen_input(store.view(), role='scientific_reviewer',
                invocation_id=model._operation_prefix)
            assert '<output_correction>' in binding[1]['prompt']
            validate_bound_model_input(binding, **binding[1])
            with pytest.raises(StateStoreError, match='source-bound input'):
                validate_bound_model_input(binding, system=binding[1]['system'],
                    prompt=binding[1]['prompt'] + ' forged approval')
            assert store.verify()['verdict'] == 'passed'
        finally:
            context.close()
