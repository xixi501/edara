"""Native journal restart and independent replay audit for whole-design review."""
from copy import deepcopy
import json

import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_proposal_review_v3 import response

from edara.agent.contracts import canonical_json_bytes
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, ProposalDesignReviewSkill
from edara.agent.proposal_review_v3 import DOSSIER_SCHEMA, validate_dossier, audit_review
from edara.agent.store_v2 import ObjectCodec, ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA


def configure(monkeypatch):
    from edara.agent.proposal_review_v3 import validate_snapshot_transition
    from edara.agent.resume_state import validate_transition
    monkeypatch.setattr(f, 'VALIDATORS', dict(f.VALIDATORS,
        review_input_snapshot=validate_snapshot_transition, resume_implementation=validate_transition))
    codec = ObjectCodec('research_artifact', DOSSIER_SCHEMA, validate_dossier, 'artifact_json')
    monkeypatch.setattr(f, 'CODECS', (*[c for c in f.CODECS if c.schema != DOSSIER_SCHEMA], codec))
    initialize = f.initialize_task
    def initialize_review(store, root):
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['scientific_reviewer'].update(request_input_token_bound=120000,
            request_output_token_bound=32768, max_input_tokens=2000000,
            max_output_tokens=1000000, max_calls=144, model_context_window=1048576,
            output_reserve=32768, safety_margin=512)
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize_review)


def bind_review(loop, transports, monkeypatch, *, invalid_first=True):
    previous = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
    previous.reviewer.review_version = 'v3'
    previous.reviewer.model.parameters['max_tokens'] = 32768
    loop.registry._skills[DESIGN_REVIEW_CAPABILITY] = ProposalDesignReviewSkill(previous.workspace,
        previous.reviewer, previous.proposer_identity, batched=True)
    transport = transports[1]
    original_response = transport.response
    def answer(prompt):
        request = json.loads(prompt)
        if not request.get('operation', '').startswith('proposal.review.'):
            return original_response(prompt)
        value = response(request)
        composition = request['inputs']['review_composition']
        if invalid_first and request['operation'] == 'proposal.review.read' and composition['attempt'] == 1:
            value['accepted'] = True
        return value
    monkeypatch.setattr(transport, 'response', answer)


def test_native_review_restart_retains_failures_receipts_and_final_judgment(tmp_path, monkeypatch):
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_review(loop, transports, monkeypatch)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transports[1].interrupt = True
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        saved = {key for key, _ in store.view().references('model_calls')}
    with f.open_store(tmp_path) as store:
        loop, policy, transports = f.setup(store)
        bind_review(loop, transports, monkeypatch)
        loop.step(created_at=f.NOW, policy_model=policy)
        dossiers = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
            if ref.object_schema == DOSSIER_SCHEMA]
        assert len(dossiers) == 1
        dossier = dossiers[0]
        assert dossier['attempts'][0]['status'] == 'invalid'
        assert dossier['attempts'][1]['attempt'] == 2
        assert dossier['attempts'][0]['call_id'] in saved
        assert len(dossier['attempts']) == transports[1].sends + 1
        assert dossier['extra_calls'] == len(dossier['attempts']) - 1
        ledger = next(store.read_object(ref) for _, ref in store.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-issue-ledger/v1')
        assert ledger['reviewer_receipt_sha256'] == dossier['final_receipt_sha256']
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_native_review_audit_rejects_modified_reading_even_with_updated_internal_hashes(tmp_path, monkeypatch):
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_review(loop, transports, monkeypatch, invalid_first=False)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert store.verify()['verdict'] == 'passed'
        dossier_ref = next(ref for _, ref in store.view().references('research_artifacts') if ref.object_schema == DOSSIER_SCHEMA)
        original = store.read_object(dossier_ref)
        changed = deepcopy(original)
        changed['reading_records'][0]['records'][0]['assessment'] = 'A fabricated reading assessment.'
        from edara.agent.skill_contracts import canonical_sha256
        row = next(r for r in changed['attempts'] if r['kind'] == 'read' and r['status'] == 'completed')
        row['payload_sha256'] = canonical_sha256(changed['reading_records'][0])
        # Structural self-consistency does not establish provenance: the native
        # replay validator must still compare against the actual model delivery.
        validate_dossier(changed)
        from edara.agent.research_execution_state import _audit_model_consumption
        import edara.agent.proposal_review_v3 as module
        original_validate = module.validate_dossier
        def tampered(value):
            checked = original_validate(value)
            return changed if checked == original else checked
        with monkeypatch.context() as local:
            local.setattr(module, 'validate_dossier', tampered)
            with pytest.raises(StateStoreError, match='independent responses|changed.*sources|differs'):
                store.verify()


@pytest.mark.parametrize('boundary', ['first_response', 'before_commit', 'legacy_before_commit', 'full_before_commit'])
def test_batched_review_reuses_saved_inputs_and_partitions_after_consumer_change(tmp_path, monkeypatch, boundary):
    from edara.agent import resume_state
    from edara.agent.model_transport import NativeResearchJSONModel
    from edara.agent.proposal_capability_routing import ProposalDesignCoordinator
    configure(monkeypatch)
    full = boundary == 'full_before_commit'
    if full:
        from edara.agent.research_work_policy import FULL_POLICY
        codec = ObjectCodec('research_artifact', 'edara.proposal-review-dossier/v3', validate_dossier, 'artifact_json')
        monkeypatch.setattr(f, 'CODECS', (*[c for c in f.CODECS if c.schema != codec.schema], codec))
        initialize = f.initialize_task
        def initialize_full(store, root):
            config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
            config['work_policy'] = FULL_POLICY
            root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
            initialize(store, root)
        monkeypatch.setattr(f, 'initialize_task', initialize_full)
    def bind(loop, transports):
        bind_review(loop, transports, monkeypatch, invalid_first=False)
        if full:
            previous = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
            previous.reviewer.review_version = 'v5'
            loop.registry._skills[DESIGN_REVIEW_CAPABILITY] = ProposalDesignReviewSkill(
                previous.workspace, previous.reviewer, previous.proposer_identity, batched=True)
            def full_answer(prompt):
                body = json.loads(prompt)
                body['inputs'].setdefault('cross_checks', [])
                return response(body)
            monkeypatch.setattr(transports[1], 'response', full_answer)
    if boundary.startswith('legacy'):
        monkeypatch.setattr(NativeResearchJSONModel, 'save_review_inputs', lambda *args: None)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind(loop, transports)
        model = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer.model
        fits = model.context_fits
        def split_reading(**messages):
            body = json.loads(messages['prompt'])
            if body['operation'] == 'proposal.review.read':
                inputs = body['inputs']
                return len(inputs['sources']) <= (len(inputs['source_manifest']) + 1) // 2
            return fits(**messages)
        monkeypatch.setattr(model, 'context_fits', split_reading)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        reducer = ProposalDesignCoordinator.reduce_execution
        def interrupt_consumer(self, context, execution):
            if execution['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY:
                raise InterruptedError('Responses saved before consumer commit')
            return reducer(self, context, execution)
        with monkeypatch.context() as crash:
            if boundary == 'first_response':
                transports[1].interrupt = True
            else:
                crash.setattr(ProposalDesignCoordinator, 'reduce_execution', interrupt_consumer)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW, policy_model=policy)
        received = {key: store.read_object(ref) for key, ref in store.view().references('model_calls')
                    if store.read_object(ref)['phase'] == 'received'}
        assert received
        if boundary != 'first_response' and not full:
            assert len(received) >= 5  # Two reading batches, coverage and final judgment.
        specs = [skill.skill_spec for _, skill in sorted(loop.registry._skills.items())]
        resume_state.bind(store, sources={'consumer.py': 'b' * 64}, skill_specs=specs, created_at=f.NOW)
    with f.open_store(tmp_path) as store:
        loop, policy, transports = f.setup(store)
        bind(loop, transports)
        model = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY).reviewer.model
        # A newer preflight implementation and different capacity partition must
        # not be needed to consume an already received response.
        with monkeypatch.context() as changed:
            changed.setattr('edara.agent.execution_preflight.execution_preflight',
                lambda *a, **k: pytest.fail('Rebuilt preflight before saved response recovery'))
            if boundary == 'first_response':
                changed.setattr(model, 'context_fits', lambda **messages: True)
            else:
                changed.setattr(model, 'context_fits', lambda **messages: pytest.fail('Re-admitted a saved request'))
                changed.setattr(transports[1], 'response', lambda *a: pytest.fail('Resent a saved request'))
            loop.step(created_at=f.NOW, policy_model=policy)
        schema = 'edara.proposal-review-dossier/v3' if full else DOSSIER_SCHEMA
        dossier = next(store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                       if ref.object_schema == schema)
        if full:
            assert dossier['input_mode'] == 'full'
        else:
            assert len(dossier['batches']) == 2
        for key, old in received.items():
            now = store.view().get('model_calls', key)
            assert now['phase'] == 'committed'
            assert all(now[field] == old[field] for field in ('request_ref', 'response_ref', 'usage'))
        if boundary != 'first_response':
            assert transports[1].sends == 0
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'
