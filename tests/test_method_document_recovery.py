from copy import deepcopy
import json
import pytest
from edara.agent import method_document_recovery as recovery
from edara.agent.proposal_contracts import build_method_design, METHOD_DOCUMENT_SCHEMA, validate_method_design
from edara.errors import ArtifactValidationError


def fields():
    from proposal_fixture import FakeProposer
    payload, _, _ = FakeProposer().design_method()
    return dict(candidate_sha256='a'*64, evidence_view_sha256='b'*64, evidence_ids=[], **payload)


def test_method_document_preserves_fields_and_old_limits():
    value = fields(); value['baseline_difference'] = ('scientific definition; ' * 210).strip()
    with pytest.raises(ArtifactValidationError): build_method_design(**value)
    doc = build_method_design(schema_version=METHOD_DOCUMENT_SCHEMA, **value)
    assert all(doc[k] == v for k, v in value.items())
    assert validate_method_design(doc) == doc
    legacy = fields(); assert build_method_design(**legacy)['schema_version'].endswith('/v1')


@pytest.mark.parametrize('bad', [dict(baseline_difference='x'*65537), dict(inputs=['x','x']), dict(mechanism=''), dict(outputs=['x'*2049])])
def test_document_does_not_relax_other_structure(bad):
    with pytest.raises(ArtifactValidationError):
        build_method_design(schema_version=METHOD_DOCUMENT_SCHEMA, **(fields() | bad))


def test_native_document_recovery_no_send_and_history(tmp_path, monkeypatch):
    import native_proposal_fixture as f
    from test_agent_native_proposal import advance_to
    from edara.agent.campaign_budget import create_usd_campaign
    from budget_fixture import _policy
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.store_v2 import ObjectRef, StateStoreError
    from edara.agent.cooperative_pause import PauseRequested
    from edara.agent.model_recovery import active_calls
    from edara.agent.output_composition import DOCUMENT_REUSE_CODEC
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    initialize = f.initialize_task
    def with_campaign(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', with_campaign)
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, recovery.CODEC, DOCUMENT_REUSE_CODEC))))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'method_document': recovery.validate_transition})
    with f.open_store(tmp_path/'run', create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        advance_to(loop, policy, 'proposal.method.design')
        transports[0].delegate.method_extra['baseline_difference'] = 'x'*4431
        loop.step(created_at=f.NOW, policy_model=policy)
        policy.transport.preferred_prefix = 'node-repair-'
        advance_to(loop, policy, 'proposal.method.design')
        obtain = transports[0].obtain
        monkeypatch.setattr(transports[0], 'obtain', lambda *a: (_ for _ in ()).throw(PauseRequested()))
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused'
        unsent = [(key,row) for key,row in active_calls(store.view()) if row['phase']=='prepared']
        assert len(unsent)==1
        req = store.read_object(ObjectRef.parse(unsent[0][1]['request_ref']))
        invocation = req['operation_id'].split(':model:')[0]
        report = recovery.preview(store.view(), invocation)
        from edara.agent.skill_contracts import canonical_sha256
        from edara.agent.output_composition import effective_payload
        assert report['method_sha256'] == canonical_sha256(recovery._candidate(store.view(), store.view().get('skill_invocations', invocation), effective_payload(store.view(), report['source_call_id'])))
        from edara.agent import output_composition
        original_payload = output_composition.effective_payload
        with monkeypatch.context() as local:
            local.setattr(output_composition, 'effective_payload', lambda *a: original_payload(*a) | {'inputs':['duplicated','duplicated']})
            with pytest.raises(ArtifactValidationError): recovery.preview(store.view(), invocation)
        class ChangedView:
            def __init__(self, field, value): self.field,self.value=field,value
            def __getattr__(self, name): return getattr(store.view(), name)
            def get(self, collection, key):
                row = store.view().get(collection, key)
                if collection=='model_calls' and key==report['source_call_id']:
                    return row | {self.field:self.value}
                return row
        with pytest.raises(StateStoreError, match='committed'):
            recovery.preview(ChangedView('phase','dispatched'), invocation)
        before = dict(store.view().references('model_calls')); sends = transports[0].sends
        tampered = dict(report, payload_sha256='0'*64)
        with pytest.raises(StateStoreError, match='stale'): recovery.apply(store,tampered,reason='invalid',created_at=f.NOW)
        recovery.apply(store, report, reason='Lossless document recovery fixture', created_at=f.NOW)
        with pytest.raises(StateStoreError): recovery.apply(store, report, reason='repeat', created_at=f.NOW)
        with pytest.raises(StateStoreError, match='excluded'): transports[0].journal.dispatch(unsent[0][0])
        monkeypatch.setattr(transports[0], 'obtain', obtain)
        loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW, policy_model=policy)
        execution = store.view().get('executions', invocation)
        assert execution['skill_result']['status'] == 'completed'
        assert execution['skill_result']['outputs']['method_sha256'] == report['method_sha256']
        assert execution['skill_result']['usage']['model_calls'] == 0
        assert transports[0].sends == sends
        assert dict(store.view().references('model_calls')) == before
        assert not store.view().references('subject_calls')
        # Grant replay reads its embedded campaign evidence, not mutable files.
        with monkeypatch.context() as local:
            from edara.agent import work_continuation
            local.setattr(work_continuation, 'budget_evidence', lambda *a: (_ for _ in ()).throw(AssertionError('live ledger read during replay')))
            assert store.verify()['verdict'] == 'passed'


def test_excluded_transport_fails_before_any_client_or_billing_access(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.model_transport import JournalModelTransport
    from edara.agent.store_v2 import StateStoreError
    monkeypatch.setattr(recovery, 'excluded_calls', lambda view: {'excluded'})
    transport = SimpleNamespace(journal=SimpleNamespace(store=SimpleNamespace(view=lambda: object())))
    with pytest.raises(StateStoreError, match='excluded'):
        JournalModelTransport._obtain_once(transport, 'excluded')
