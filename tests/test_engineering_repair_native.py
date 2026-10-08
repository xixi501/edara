"""Source-bound engineering continuation through native history and frozen drafts."""
from copy import deepcopy
import json
import pytest
import native_proposal_fixture as f
from budget_fixture import _policy
from test_agent_native_proposal import advance_to
from test_agent_proposal_composition_native import configure_root
from test_proposal_local_drafts_native import bind_v3
from edara.agent import engineering_repair as repair, runtime, stage_checkpoints as cp
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY, MinimumExperimentDesignSkill


def interrupted_proposal(tmp_path, monkeypatch):
    from edara.agent import proposal_drafts
    from edara.agent.stage_boundary import arm
    monkeypatch.setattr(f, 'CODECS', tuple(dict.fromkeys((*f.CODECS, proposal_drafts.CODEC, proposal_drafts.CODEC_V2))))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {
        'proposal_drafts': proposal_drafts.validate_transition,
        'checkpoints': cp.validate_continuation_transition})
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(), scope_limits_microusd={})
    configure_root(monkeypatch, allocation=True)
    initialize = f.initialize_task
    def add_authorities(store, root):
        from test_subject_api import _subject_runtime_config
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        config['subject_api'] = dict(schema_version='edara.subject-api-catalog/v1',
            ports={'subject':_subject_runtime_config()})
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA,
            canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', add_authorities)
    source = tmp_path/'source'
    with f.open_store(source, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        parts = bind_v3(loop, transports, monkeypatch, version='v4')
        adapt = parts.fault
        def fault(node, request, payload):
            # Keep the v2 fixture's scientific adaptation but omit its deliberate core typo.
            if adapt:
                adapt(node, request, payload)
            if node == 'core':
                payload.pop('schema_version', None)
            if node == 'analysis':
                from edara.agent.api_analysis import PLAN_SCHEMA_V2, MEAN_PARAMETERS
                payload['analysis_plan'].update(schema_version=PLAN_SCHEMA_V2,
                    oracle_registry_id='mean-judgment-v1', oracle_parameters=deepcopy(MEAN_PARAMETERS),
                    external_validation_cases=None)
                payload['analysis_plan']['unit_of_analysis'] = 'Unapproved alternative unit'
        parts.fault = fault
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment':loop._draft_fixture_commitment}
            if action.get('experiment_commitment_schema') else decision)
        arm(store, created_at=f.NOW)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        save = proposal_drafts.save
        def interrupted_save(model, record, *, receipt=None):
            result = save(model, record, receipt=receipt)
            if record['node_id'] == 'analysis':
                raise InterruptedError('Persisted invalid analysis before another request.')
            return result
        with monkeypatch.context() as interruption:
            interruption.setattr(proposal_drafts, 'save', interrupted_save)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW, policy_model=policy)
        loop.pause(created_at=f.NOW, reason_code='engineering_failure',
            diagnostic={'error_type':'OfflineInterruption', 'message':'Preserved for formal repair.'})
        assert len(store.view().references('proposal_drafts')) == 2
        assert store.verify()['verdict'] == 'passed'
    target_spec = MinimumExperimentDesignSkill(None, f.p.FakeProposer(), composite='v5').skill_spec
    monkeypatch.setattr(runtime, 'skill_specs', lambda config: [target_spec])
    sources = {'agent/proposal_repair_fixture.py':'b'*64}
    monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
    return source, binding, sources


def preview_for(store, sources):
    changes = cp.change_template(cp.effective_sources(store.view()), sources)
    for item in changes['changes']:
        item.update(invalidates_from='design_ready', reason='Versioned representation repair; old contracts replay unchanged.')
    return repair.preview(store, changes, sources, reason='Fix shared-field representation without changing the scientific selection.')


def test_native_repair_preview_apply_preserves_full_history_and_original_selection(tmp_path, monkeypatch):
    source, binding, sources = interrupted_proposal(tmp_path, monkeypatch)
    with f.open_store(source) as store:
        head = store.head()
        references = dict(store.view().references('model_calls'))
        draft_ref = store.view().references('proposal_drafts')[0][1]
        draft = store.view().read_object(draft_ref)
        with pytest.raises(StateStoreError, match='fixed read scope'):
            store.view().read_object(ObjectRef.parse(draft['receipt_ref']))
        receipt = store.view().read_linked_object(draft_ref, 'receipt_ref')
        assert receipt == store.read_object(ObjectRef.parse(draft['receipt_ref']))
        from dataclasses import replace
        with pytest.raises(StateStoreError, match='fixed read scope'):
            store.view().read_linked_object(replace(draft_ref, sha256='f'*64), 'receipt_ref')
        with pytest.raises(StateStoreError, match='absent'):
            store.view().read_linked_object(draft_ref, 'made_up_receipt_ref')
        with pytest.raises(StateStoreError):
            store.view().read_linked_object(draft_ref, 'candidate')
        report = preview_for(store, sources)
        assert store.head() == head
        assert report['repair']['seed']['counts']['analysis'] == 1
        assert len(report['repair']['superseded_call_ids']) == 2
        candidate = deepcopy(report)
        candidate['repair']['original_inputs']['candidate_sha256'] = 'f'*64
        from edara.agent.store_v2 import digest
        candidate['preview_sha256'] = digest({k:v for k,v in candidate.items() if k!='preview_sha256'})
        with pytest.raises(StateStoreError, match='preview changed'):
            repair.apply(store, candidate, tmp_path/'tampered', created_at=f.NOW)
        assert not (tmp_path/'tampered').exists()
        def interrupted_copy(*args, **kwargs):
            raise InterruptedError('Interrupted after unique campaign claim, before copying.')
        with monkeypatch.context() as interruption:
            interruption.setattr(store, 'copy_prefix_for_replay', interrupted_copy)
            with pytest.raises(InterruptedError):
                repair.apply(store, report, tmp_path/'successor', created_at=f.NOW)
        assert not (tmp_path/'successor').exists()
        with CampaignLedger(binding, scope_id=head.run_id) as ledger:
            assert len(ledger.repair_claims()) == 1
        result = repair.apply(store, report, tmp_path/'successor', created_at=f.NOW)
        assert result['audit']['verdict'] == result['prefix_audit']['verdict'] == 'passed'
        assert store.head() == head
        duplicate = repair.apply(store, report, tmp_path/'different-directory', created_at=f.NOW)
        assert duplicate['idempotent_reuse'] is True
        assert duplicate['destination'] == result['destination']
        assert not (tmp_path/'different-directory').exists()
        assert 'transferred' in repair.checkpoint_repair_blocker(store.view())
        with pytest.raises(StateStoreError, match='transferred ownership'):
            cp.restore(store, {}, tmp_path/'ordinary-bypass', created_at=f.NOW)
        assert not (tmp_path/'ordinary-bypass').exists()
    with f.open_store(tmp_path/'successor') as child:
        assert 'cannot discard' in repair.checkpoint_repair_blocker(child.view())
        with pytest.raises(StateStoreError, match='cannot discard'):
            cp.restore(child, {}, tmp_path/'child-bypass', created_at=f.NOW)
        from edara.agent.run_control import run_status
        snapshot = run_status(child.view())['engineering_repair']
        assert snapshot['successor_status'] == 'not_started'
        assert snapshot['cumulative_part_attempts'] == {'core':1,'analysis':1}
        pending = repair.pending_repair(child.view())
        assert pending['source_turn_ref'] == report['repair']['source_turn_ref']
        assert pending['original_inputs'] == report['repair']['original_inputs']
        assert dict(child.view().references('model_calls')) == references
        assert child.view().get('run_control','current')['status'] == 'paused'
        assert repair.superseded_invocations(child.view()) == {report['repair']['source_invocation_id']}
        from edara.agent.model_recovery import active_calls
        assert all(row['phase'] == 'committed' for _,row in active_calls(child.view()))
        from edara.agent.turn_state import pending_turn
        assert pending_turn(child.view()) is None
        assert not child.view().references('subject_calls')
        assert child.verify()['verdict'] == 'passed'
        assert repair.superseded_invocations(child.view(head)) == set()
        with CampaignLedger(binding, scope_id=result['branch_id']) as ledger:
            repair.assert_active_scope(child, ledger)
            assert ledger.receipt()['totals']['attempted_calls'] == 0
        from test_proposal_parts_v5_native import bind_owned
        loop, policy, transports = f.setup(child)
        owned = bind_owned(loop, transports, monkeypatch)
        previous_turns = dict(child.view().references('turn_decisions'))
        loop.resume(created_at=f.NOW, verify=False)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert repair.pending_repair(child.view()) is None
        snapshot = run_status(child.view())['engineering_repair']
        assert snapshot['successor_status'] == 'completed'
        assert snapshot['cumulative_part_attempts']['analysis'] == 2
        assert snapshot['cumulative_extra_attempts'] == 1
        assert dict(child.view().references('turn_decisions')) == previous_turns
        assert transports[0].sends == 5
        assert not any(request['inputs']['composition']['node_id'] == 'core' for request in owned.requests)
        records = [child.read_object(ref) for _,ref in child.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v2']
        assert len(records) == 1
        assert len(records[0]['attempts']) == 7 and records[0]['extra_attempts'] == 1
        analysis = [row for row in records[0]['attempts'] if row['node_id'] == 'analysis']
        assert [row['attempt'] for row in analysis] == [1, 2]
        assert not child.view().references('subject_calls')
        assert child.verify()['verdict'] == 'passed'
    with f.open_store(source) as old, CampaignLedger(binding, scope_id=head.run_id) as ledger:
        with pytest.raises(StateStoreError, match='transferred ownership'):
            repair.assert_active_scope(old, ledger)


def test_native_serial_repair_inherits_second_invalid_attempt_and_finishes_third(tmp_path, monkeypatch):
    from edara.agent import proposal_drafts
    from test_proposal_parts_v5_native import bind_owned
    source, binding, sources = interrupted_proposal(tmp_path, monkeypatch)
    with f.open_store(source) as store:
        first = preview_for(store, sources)
        result = repair.apply(store, first, tmp_path/'second', created_at=f.NOW)
    with f.open_store(tmp_path/'second') as child:
        loop, policy, transports = f.setup(child)
        def malformed_patch(node, request, payload):
            if node == 'analysis':
                assert request['inputs']['composition']['attempt'] == 2
                payload['unrequested_metadata'] = 'A structural error, not a scientific revision.'
        bind_owned(loop, transports, monkeypatch, fault=malformed_patch)
        old_turns = dict(child.view().references('turn_decisions'))
        preserved_calls = dict(child.view().references('model_calls'))
        save = proposal_drafts.save
        def interrupt_after_saved_invalid(model, record, **kwargs):
            value = save(model, record, **kwargs)
            if record['node_id'] == 'analysis':
                assert record['attempt'] == 2 and record['status'] == 'unvalidated'
                assert record['raw_output'] is not None
                raise InterruptedError('Second complete analysis response persisted before another request.')
            return value
        loop.resume(created_at=f.NOW, verify=False)
        with monkeypatch.context() as interruption:
            interruption.setattr(proposal_drafts,'save',interrupt_after_saved_invalid)
            with pytest.raises(InterruptedError):
                loop.step(created_at=f.NOW,policy_model=policy)
        assert transports[0].sends == 1
        loop.pause(created_at=f.NOW,reason_code='engineering_failure',
            diagnostic=dict(error_type='OfflineInterruption',message='Repair representation again with counters intact.'))
        sources = {'agent/proposal_repair_fixture.py':'c'*64}
        monkeypatch.setattr(runtime,'package_sources',lambda:sources)
        second = preview_for(child,sources)
        assert second['repair']['lineage_id'] == first['repair']['lineage_id']
        assert second['repair']['seed']['counts'] == {'core':1,'analysis':2}
        assert second['repair']['seed']['extra_attempts'] == 1
        assert len(second['repair']['seed']['entries']) == 3
        result = repair.apply(child,second,tmp_path/'third',created_at=f.NOW)
        assert result['campaign_claim']['sequence'] == 2
        with CampaignLedger(binding,scope_id=second['source_scope']) as ledger:
            with pytest.raises(StateStoreError,match='transferred ownership'):
                repair.assert_active_scope(child,ledger)
    with f.open_store(tmp_path/'third') as final:
        loop, policy, transports = f.setup(final)
        owned = bind_owned(loop,transports,monkeypatch)
        assert all(final.view().reference('model_calls',key) == ref for key,ref in preserved_calls.items())
        loop.resume(created_at=f.NOW,verify=False)
        loop.step(created_at=f.NOW,policy_model=policy)
        assert repair.pending_repair(final.view()) is None
        from edara.agent.run_control import run_status
        snapshot = run_status(final.view())['engineering_repair']
        assert snapshot['successor_status'] == 'completed'
        assert snapshot['cumulative_part_attempts']['analysis'] == 3
        assert snapshot['cumulative_extra_attempts'] == 2
        assert dict(final.view().references('turn_decisions')) == old_turns
        assert transports[0].sends == 5
        assert not any(request['inputs']['composition']['node_id'] == 'core' for request in owned.requests)
        compositions = [final.read_object(ref) for _,ref in final.view().references('research_artifacts')
            if ref.object_schema == 'edara.proposal-composition/v2']
        assert len(compositions) == 1
        record = compositions[0]
        assert len(record['attempts']) == 8 and record['extra_attempts'] == 2
        assert [row['attempt'] for row in record['attempts'] if row['node_id'] == 'analysis'] == [1,2,3]
        assert len(record['inherited_call_ids']) == 3
        assert len(repair.superseded_invocations(final.view())) == 2
        assert not final.view().references('subject_calls')
        assert final.verify()['verdict'] == 'passed'
        with CampaignLedger(binding,scope_id=result['branch_id']) as ledger:
            repair.assert_active_scope(final,ledger)
            assert len(ledger.repair_claims()) == 2
            assert ledger.receipt()['totals']['attempted_calls'] == 0
