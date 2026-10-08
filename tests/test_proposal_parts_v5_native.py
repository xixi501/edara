"""V5 draft provenance through native journal, restart and deterministic audit."""
from copy import deepcopy
import json

import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_agent_proposal_composition_native import configure_root, bind_parts
from test_proposal_parts_v5 import owned_fixture
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    MinimumExperimentDesignSkill, ProposalDesignReviseSkill)
from edara.agent.proposal_drafts import CODEC, CODEC_V2, COLLECTION, validate_transition
from edara.agent.store_v2 import ObjectRef, CommitBatch, StateUpdate, StateStoreError
from edara.agent.skill_contracts import canonical_sha256


def configure_owned(monkeypatch):
    from edara.agent.proposal_escalation import CODEC as ESCALATION_CODEC
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, CODEC, CODEC_V2, ESCALATION_CODEC))))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'proposal_drafts':validate_transition})
    configure_root(monkeypatch, allocation=True)
    initialize = f.initialize_task
    def with_catalog(store, root):
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.task_state import CAPSULE_SCHEMA
        from test_subject_api import _subject_runtime_config
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['subject_api'] = dict(schema_version='edara.subject-api-catalog/v1',
            ports={'subject':_subject_runtime_config()})
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', with_catalog)


def bind_owned(loop, transports, monkeypatch, *, fault=None):
    bind_parts(loop, transports, monkeypatch, version='v2')
    owned = owned_fixture(fault=fault)[2]
    transport = transports[0]
    old_response = transport.response
    def response(prompt):
        if json.loads(prompt.split('\n<output_correction>', 1)[0]).get('operation', '').startswith('proposal.composition.'):
            return owned.call_proposal_part(system='fixture', prompt=prompt, max_tokens=32768)[0]
        return old_response(prompt)
    monkeypatch.setattr(transport, 'response', response)
    for capability, cls in ((EXPERIMENT_DESIGN_CAPABILITY,MinimumExperimentDesignSkill),
            (DESIGN_REVISE_CAPABILITY,ProposalDesignReviseSkill)):
        old = loop.registry.resolve(capability)
        old.proposer.parts_version = 'v5'
        from edara.agent.execution_preflight import frozen_subject_config
        from edara.agent.subject_api import subject_api_ports
        catalog = [dict(port=name,identity=s['identity'],limits=s['limits'])
            for name,s in subject_api_ports(frozen_subject_config(old.workspace.store.view()))]
        extra = dict(subject_api_catalog=catalog) if capability==EXPERIMENT_DESIGN_CAPABILITY else {}
        loop.registry._skills[capability] = cls(old.workspace,old.proposer,composite='v5',**extra)
    return owned


def test_native_owned_drafts_restart_reuses_saved_outputs_and_audits(tmp_path, monkeypatch):
    configure_owned(monkeypatch)
    def fault(node, request, payload):
        if node=='core' and request['inputs']['composition']['attempt']==1:
            payload['extra_metadata'] = 'not part of the output'
    with f.open_store(tmp_path,create=True) as store:
        loop, policy, transports = f.setup(store,initialize=True)
        bind_owned(loop,transports,monkeypatch,fault=fault)
        from test_experiment_commitment import commitment
        policy.transport.decision_transform = lambda view,action,decision: (
            decision | {'experiment_commitment':commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        advance_to(loop,policy,EXPERIMENT_DESIGN_CAPABILITY)
        import edara.agent.proposal_drafts as drafts
        save = drafts.save
        def interrupted(model,record,**kwargs):
            value = save(model,record,**kwargs)
            if record['node_id']=='analysis':
                raise InterruptedError('after complete validated draft persisted')
            return value
        with monkeypatch.context() as local:
            local.setattr(drafts,'save',interrupted)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW,policy_model=policy)
        before_calls = {key for key,_ in store.view().references('model_calls')}
        before_drafts = {key for key,_ in store.view().references(COLLECTION)}
        assert len(before_drafts)==3
    with f.open_store(tmp_path) as store:
        loop,policy,transports=f.setup(store)
        bind_owned(loop,transports,monkeypatch,fault=fault)
        loop.step(created_at=f.NOW,policy_model=policy)
        records = [store.read_object(ref) for _,ref in store.view().references('research_artifacts')
            if ref.object_schema=='edara.proposal-composition/v2']
        assert len(records)==1 and len(records[0]['attempts'])==7
        assert records[0]['extra_attempts']==1
        assert transports[0].sends==4
        assert len({key for key,_ in store.view().references('model_calls')}-before_calls)==4
        assert before_drafts <= {key for key,_ in store.view().references(COLLECTION)}
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'
        draft=next(store.read_object(ref) for _,ref in store.view().references(COLLECTION)
            if store.read_object(ref)['node_id']=='analysis')
        tampered=deepcopy(draft)
        tampered['candidate']['analysis_plan']['unit_of_analysis']='Tampered inherited unit'
        tampered['candidate_sha256']=canonical_sha256(tampered['candidate'])
        ref=store.put_object('proposal_draft',tampered)
        head=store.head()
        with pytest.raises(StateStoreError,match='deterministic source assembly'):
            store.commit(head,CommitBatch((StateUpdate(COLLECTION,canonical_sha256(tampered),ref),),
                (ref,ObjectRef.parse(tampered['receipt_ref'])),reason='fixture_tamper'))
        assert store.head()==head
