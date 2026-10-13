"""Native bounded recovery of an unvalidated saved response; no live calls."""
from copy import deepcopy
import json

import pytest

import native_proposal_fixture as f
from edara.agent import engineering_repair as repair, runtime, stage_checkpoints as cp
from edara.agent.campaign_budget import CampaignLedger
from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError
from edara.agent.task_state import read_task_root
from test_agent_native_proposal import advance_to


def test_native_saved_comparison_recovery_keeps_history_budget_and_completes(tmp_path, monkeypatch):
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, response_recovery=True)


def exercise_response_recovery(store, loop, policy, transports, install, author, review, tmp_path, monkeypatch, *, capacity_takeover=None):
    from edara.agent.output_composition import raw_payload, effective_payload, NORMALIZED_SCHEMA
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_response_protocol import VERSION
    from edara.agent.proposal_repair_seed import RESPONSE_SEED
    from edara.agent import proposal_delivery as delivery
    from edara.agent.model_recovery import active_calls

    def supported_null(prompt):
        value = review(prompt)
        if json.loads(prompt)['operation'] == 'compare_hypotheses':
            for assessment in value['assessments']:
                for check in assessment['checks']:
                    check.update(status='supported', verification=None)
        return value

    advance_to(loop, policy, 'proposal.hypothesis.select')
    # Preserve the exact old request/response before scientific commit. The
    # interruption is a recorded engineering failure, not a scientific verdict.
    monkeypatch.setattr(transports[1], 'response', supported_null)
    transports[1].interrupt = True
    with pytest.raises(InterruptedError, match='saved'):
        loop.step(created_at=f.NOW, policy_model=policy)
    loop.pause(created_at=f.NOW, reason_code='engineering_failure',
        diagnostic=dict(error_type='OfflineInterruption', message='Complete comparison saved before commit.'))
    received = [(key, row) for key, row in active_calls(store.view()) if row['phase'] == 'received']
    assert len(received) == 1
    source_call, source_row = received[0]
    source_request = store.read_object(ObjectRef.parse(source_row['request_ref']))
    source_body = json.loads(scientific_prompt(store.view(), source_request))
    assert 'response_contract' not in source_body
    source_raw = raw_payload(store.view(), source_call)
    assert all(check['verification'] is None for row in source_raw['assessments'] for check in row['checks'])
    source_refs = dict(store.view().references('model_calls'))
    head = store.head()
    config = json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
    campaign = config['campaign']
    with CampaignLedger(campaign, scope_id=store.run_id) as ledger:
        ledger.bind_request('uncertain-source-delivery', 'd' * 64)
        reservation = ledger.reserve(base_url='https://provider.test/v1', model='model-a',
            input_token_upper_bound=100, output_token_limit=100)
        ledger.retain_uncertain(reservation, 'interrupted_after_reservation')
        assert ledger.scope_budget_summary()['allocations'][0]['charged_cost_microusd'] == 300
    invocation = store.view().get('skill_invocations', source_request['operation_id'].split(':model:', 1)[0])['invocation']
    allowed = set(invocation['inputs'].values())
    refs = [ref.as_dict() for _, ref in store.view().references('research_artifacts')
        if ref.sha256 in allowed and ref.object_schema.startswith('edara.proposal-evidence-view/')]
    assert len(refs) == 1
    questions = [dict(question='Which target conditions remain unsupported by the retained sources?', source_refs=refs)]
    sources = dict(runtime.package_sources(), fixture='a' * 64)
    monkeypatch.setattr(runtime, 'package_sources', lambda: sources)
    monkeypatch.setattr(runtime, 'skill_specs', lambda config: [s.skill_spec for _, s in sorted(loop.registry._skills.items())])
    changes = cp.change_template(cp.effective_sources(store.view()), sources)
    for change in changes['changes']:
        change.update(invalidates_from='design_ready', reason='Version four-stage response delivery; retain reviewed evidence.')
    report = repair.preview(store, changes, sources, reason='Bound complete saved response and diagnostic questions.',
        response_recovery=dict(source_call_id=source_call, diagnostic_questions=questions))
    assert report['repair']['schema_version'] == repair.RESPONSE_REPAIR
    assert report['repair']['seed']['schema_version'] == RESPONSE_SEED
    assert report['repair']['seed']['normalization']['changes']
    assert report['repair']['response_window']['assisted_development'] is True
    destination = tmp_path/'response-successor'
    result = repair.apply(store, report, destination, created_at=f.NOW)
    assert result['new_model_calls'] == 0
    assert result['audit_scope'] == 'checkpoint_integrity_and_new_transition'
    assert store.head() == head
    again = repair.apply(store, report, tmp_path/'duplicate', created_at=f.NOW)
    assert again['idempotent_reuse'] is True and again['destination'] == str(destination)
    assert not (tmp_path/'duplicate').exists()
    with CampaignLedger(campaign, scope_id=store.run_id) as ledger:
        with pytest.raises(StateStoreError, match='transferred'):
            repair.assert_active_scope(store, ledger)
    # The exact copied head was checked by apply; combine full domain audit
    # with the final saved-response replay, once the frozen run is complete.
    with AgentStateStoreV2.open(destination, codecs=f.CODECS, validators=f.VALIDATORS,
            writable=True, audit_on_open=False) as child:
        assert all(child.view().reference('model_calls', key) == ref for key, ref in source_refs.items())
        assert raw_payload(child.view(), source_call) == source_raw
        record = json.loads(child.read_blob(child.view().reference('checkpoint_continuations', result['branch_id'])))
        assert record['schema_version'] == repair.CONTINUATION_RESPONSE
        assert record['source_ancestor_scopes'] == []
        ancestors = cp.ancestor_scopes(child.view())
        assert ancestors == [store.run_id]
        with CampaignLedger(campaign, scope_id=result['branch_id'], ancestor_scopes=ancestors) as ledger:
            repair.assert_active_scope(child, ledger)
            allocation = ledger.scope_budget_summary()['allocations'][0]
            assert allocation['limit_microusd'] == 24_000_000
            assert allocation['charged_cost_microusd'] == 300
        resumed, next_policy, next_transports = f.setup(child)
        install(resumed)
        captured = []
        def child_review(prompt):
            body = json.loads(prompt)
            if body['operation'] == 'compare_hypotheses':
                assert body['response_contract']['schema_version'] == VERSION
                assert body['development_feedback']['diagnostic_questions'] == questions
                assert 'output_correction' not in body
                assert body['response_delivery']['stage'] == 'comparison'
                captured.append(deepcopy(body))
            return supported_null(prompt)
        monkeypatch.setattr(next_transports[0], 'response', author)
        monkeypatch.setattr(next_transports[1], 'response', child_review)
        resumed.resume(created_at=f.NOW, verify=False)
        if capacity_takeover is not None:
            return capacity_takeover(child, resumed, next_policy, tmp_path, monkeypatch)
        resumed.step(created_at=f.NOW, policy_model=next_policy)
        assert repair.pending_repair(child.view()) is None
        advance_to(resumed, next_policy, 'proposal.design.review')
        resumed.step(created_at=f.NOW, policy_model=next_policy)
        packet = delivery.load_packet(child.view())
        assert packet['completion']['experiment_status'] == 'not_run'
        assert packet['completion']['review_status'] == 'open_issues'
        assert packet['materials']['candidate']['parent_candidate_id'] == packet['materials']['candidates']['candidates'][1]['candidate_id']
        assert len(captured) == 1
        normalizations = [child.read_object(ref) for _, ref in child.view().references('output_compositions')
            if ref.object_schema == NORMALIZED_SCHEMA]
        assert len(normalizations) == 1
        normalized_call = normalizations[0]['call_id']
        assert normalized_call != source_call
        assert all(check['verification'] == '' for row in effective_payload(child.view(), normalized_call)['assessments'] for check in row['checks'])
        assert raw_payload(child.view(), source_call) == source_raw
        assert not child.view().references('subject_calls')
        assert repair.pending_repair(child.view()) is None
        def no_send(*args):
            raise AssertionError('Final saved replay must not send.')
        for transport in next_transports:
            monkeypatch.setattr(transport, 'obtain', no_send)
        assert child.verify()['verdict'] == 'passed'
