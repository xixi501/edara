"""Local drafts through native calls, process restart and independent replay."""
from copy import deepcopy
import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_agent_proposal_composition_native import configure_root, bind_parts, composition_records
from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY, MinimumExperimentDesignSkill, ProposalDesignReviseSkill
from edara.agent.proposal_drafts import COLLECTION
from edara.agent.store_v2 import CommitBatch, ObjectRef, StateStoreError, StateUpdate
from edara.agent.skill_contracts import canonical_sha256


def bind_v3(loop, transports, monkeypatch, *, version="v3", **kwargs):
    result=bind_parts(loop,transports,monkeypatch,version='v2',**kwargs)
    adapt=result.fault
    def initial_candidate_error(node,request,payload):
        outcome=adapt(node,request,payload) if adapt else None
        if node=='core' and request['inputs']['composition']['attempt']==1:
            payload['schema_version']='not-a-part-field'
        return outcome
    result.fault=initial_candidate_error
    for cap, cls in ((EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill),
                     (DESIGN_REVISE_CAPABILITY,ProposalDesignReviseSkill)):
        old=loop.registry.resolve(cap)
        old.proposer.parts_version=version
        from edara.agent.execution_preflight import frozen_subject_config
        from edara.agent.subject_api import subject_api_ports
        catalog = [dict(port=name,identity=s['identity'],limits=s['limits'])
            for name,s in subject_api_ports(frozen_subject_config(old.workspace.store.view()))]
        extra = dict(subject_api_catalog=catalog) if cap==EXPERIMENT_DESIGN_CAPABILITY else {}
        loop.registry._skills[cap]=cls(old.workspace,old.proposer,composite=version,**extra)
    from test_experiment_commitment import commitment
    loop._draft_fixture_commitment = commitment(collection_call_limit=50)
    return result


@pytest.mark.parametrize('version', ['v3', 'v4'])
def test_native_drafts_restart_reuses_responses_and_replays_sources(tmp_path,monkeypatch,version):
    from edara.agent.proposal_drafts import CODEC, validate_transition
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CODEC))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'proposal_drafts':validate_transition})
    configure_root(monkeypatch,allocation=True)
    initialize=f.initialize_task
    def with_catalog(store,root):
        import json
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.task_state import CAPSULE_SCHEMA
        from test_subject_api import _subject_runtime_config
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['subject_api']=dict(schema_version='edara.subject-api-catalog/v1', ports={'subject':_subject_runtime_config()})
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(f,'initialize_task',with_catalog)
    with f.open_store(tmp_path,create=True) as store:
        loop,policy,transports=f.setup(store,initialize=True)
        bind_v3(loop,transports,monkeypatch,version=version,truncate=True,interrupt=True)
        policy.transport.decision_transform=lambda view,action,decision: (
            decision | {'experiment_commitment':loop._draft_fixture_commitment}
            if action.get('experiment_commitment_schema') else decision)
        advance_to(loop,policy,EXPERIMENT_DESIGN_CAPABILITY)
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW,policy_model=policy)
        before={k for k,_ in store.view().references('model_calls')}
        before_drafts={k for k,_ in store.view().references(COLLECTION)}
        assert before_drafts
        assert any(store.view().get(COLLECTION,k)['status']=='unvalidated' for k in before_drafts)
    with f.open_store(tmp_path) as store:
        loop,policy,transports=f.setup(store)
        bind_v3(loop,transports,monkeypatch,version=version,truncate=True)
        loop.step(created_at=f.NOW,policy_model=policy)
        record=composition_records(store)[0]
        assert record['implementation']=='proposal-parts/'+version
        assert len(record['attempts'])==9 and record['extra_attempts']==3
        assert transports[0].sends==3
        assert len({k for k,_ in store.view().references('model_calls')}-before)==3
        assert before_drafts <= {k for k,_ in store.view().references(COLLECTION)}
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict']=='passed'
        draft=next(store.read_object(ref) for _,ref in store.view().references(COLLECTION)
            if store.read_object(ref)['node_id']=='analysis')
        tampered=deepcopy(draft)
        tampered['candidate']['analysis_plan']['question']='Changed after provider response.'
        tampered['candidate_sha256']=canonical_sha256(tampered['candidate'])
        ref=store.put_object('proposal_draft',tampered)
        receipt=ObjectRef.parse(tampered['receipt_ref'])
        head=store.head()
        with pytest.raises(StateStoreError,match='complete source JSON'):
            store.commit(head,CommitBatch((StateUpdate(COLLECTION,canonical_sha256(tampered),ref),),
                (ref,receipt),reason='fixture_tamper'))
        assert store.head()==head
        for mutation,diagnostic in (('ordinal','source request'),('history','diagnostic history')):
            tampered=deepcopy(draft)
            if mutation=='ordinal':
                tampered['ordinal']+=1
            else:
                tampered['error_history'].append(dict(path='/invented',code='tampered',
                    message='No source for this earlier error.',owner='analysis',kind='structural'))
            ref=store.put_object('proposal_draft',tampered)
            with pytest.raises(StateStoreError,match=diagnostic):
                store.commit(head,CommitBatch((StateUpdate(COLLECTION,canonical_sha256(tampered),ref),),
                    (ref,ObjectRef.parse(tampered['receipt_ref'])),reason='fixture_history_tamper'))
            assert store.head()==head
