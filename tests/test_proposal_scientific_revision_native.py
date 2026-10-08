"""An explicit science refusal enters the existing Policy revision cycle."""
import json

import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_proposal_parts_v5_native import configure_owned, bind_owned
from test_research_revision import method_producer
from test_experiment_commitment import commitment
from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
from edara.agent.research_revision import AUTONOMOUS_SCHEMA, autonomous_request, pending_requests
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.execution_state import read_skill_executions
from edara.agent.plan_state import read_plan


def test_scientific_refusal_is_paid_and_policy_revises_real_upstream_method(tmp_path, monkeypatch):
    configure_owned(monkeypatch)
    from edara.agent.proposal_escalation import CODEC
    monkeypatch.setattr(f,'CODECS',tuple(dict.fromkeys((*f.CODECS,CODEC))))
    def fault(node, request, payload):
        if node == 'analysis':
            payload.clear()
            payload['scientific_revision_required'] = 'The frozen sampling unit does not identify the method contrast.'
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_owned(loop, transports, monkeypatch, fault=fault)
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        old_turn = advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        original = method_producer(store.view())
        original_sha = original['output_bindings']['method_sha256']
        before = {key for key,_ in store.view().references('model_calls')}
        loop.step(created_at=f.NOW, policy_model=policy)
        executions = read_skill_executions(store.view())
        failed = next(e for e in reversed(executions)
            if e['skill_invocation']['capability_id'] == EXPERIMENT_DESIGN_CAPABILITY)
        assert failed['skill_result']['reason_code'] == 'proposal_scientific_revision_required'
        assert failed['skill_result']['usage']['model_calls'] == 2
        new_calls = [store.read_object(ref) for key,ref in store.view().references('model_calls') if key not in before]
        assert len(new_calls) == 2 and all(call['phase'] == 'committed' for call in new_calls)
        requests = pending_requests(store.view())
        assert len(requests) == 1
        request = requests[0]
        assert request['schema_version'] == AUTONOMOUS_SCHEMA
        assert request['target_ref']['sha256'] == original_sha
        escalation_ref = ObjectRef.parse(request['origin']['draft_ref'])
        escalation = store.read_object(escalation_ref)
        assert escalation['source_kind'] == 'model_refusal'
        source_draft = store.read_object(ObjectRef.parse(escalation['source_part_ref']))
        assert source_draft['raw_output']['scientific_revision_required'] in request['instructions']
        assert source_draft['call_id'] == request['origin']['source_call_id']
        receipts = [store.read_object(ObjectRef.parse(store.read_object(ref)['receipt_ref']))
            for _,ref in store.view().references('proposal_drafts')]
        assert failed['skill_result']['usage']['cost_microusd'] == sum(r['cost_microusd'] or 0 for r in receipts)
        from edara.agent.native_routing import native_routing_context
        from edara.agent.output_feedback import repair_choices
        assert not repair_choices(native_routing_context(store.view()))
        core = next(ref for _,ref in store.view().references('proposal_drafts')
            if store.read_object(ref)['node_id'] == 'core')
        with pytest.raises(StateStoreError, match='escalation fields'):
            autonomous_request(store.view(), ObjectRef.parse(request['origin']['feedback_ref']), core, created_at=f.NOW)
        class AlteredFeedbackView:
            def __getattr__(self,name):
                return getattr(store.view(),name)
            def read_object(self,ref):
                value=store.view().read_object(ref)
                if ref.as_dict()==request['origin']['feedback_ref']:
                    value['errors']['proposal_scientific_revision_required']='Switch to an unrelated question.'
                return value
        with pytest.raises(StateStoreError,match='saved scientific refusal'):
            autonomous_request(AlteredFeedbackView(),ObjectRef.parse(request['origin']['feedback_ref']),
                escalation_ref,created_at=f.NOW)
        transports[0].delegate.method_extra = {'mechanism': 'Define and preserve the sampled observation unit before applying the fixed correction.'}
        policy.transport.preferred_prefix = 'node-revision-'
        advance_to(loop, policy, 'proposal.method.design')
        loop.step(created_at=f.NOW, policy_model=policy)
        revised = method_producer(store.view())
        revised_sha = revised['output_bindings']['method_sha256']
        assert revised_sha != original_sha
        # Check the actual next Proposer capture, not only the source helper.
        revised_requests = [store.read_object(ref) for _, ref in store.view().references('model_requests')
            if store.read_object(ref)['operation_id'].startswith(revised['invocation_id'] + ':model:')]
        assert len(revised_requests) == 1
        revised_context = store.read_object(ObjectRef.parse(revised_requests[0]['context_ref']))
        marker = 'Autonomous scientific revision request (does not override source validity or scientific review):\n'
        frozen_revision = json.loads(revised_context['messages'][0]['content'].split(marker, 1)[1])
        projection = frozen_revision['failed_scientific_source']
        from edara.agent.proposal_scientific_source import scientific_revision_source
        assert projection == scientific_revision_source(store.view(), request)
        assert projection['candidate'] == source_draft['candidate']
        assert projection['candidate_status'] == 'unvalidated_requires_scientific_revision'
        assert projection['escalation_ref'] == escalation_ref.as_dict()
        assert projection['source_part_ref'] == escalation['source_part_ref']
        assert store.read_object(escalation_ref) == escalation
        assert store.read_object(ObjectRef.parse(escalation['source_part_ref'])) == source_draft
        assert store.view().get('revision_outcomes', request['request_id'])['replacements'][original_sha] == revised_sha
        nodes = {n['node_id']: n for n in read_plan(store.view())['nodes']}
        assert nodes[original['plan_node_id']]['state'] == 'invalidated'
        assert nodes[failed['skill_invocation']['plan_node_id']]['state'] == 'invalidated'
        assert not pending_requests(store.view())
        next_turn = advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        assert next_turn['turn_id'] != old_turn['turn_id']
        assert next_turn['policy_decision']['experiment_commitment']
        contexts = [store.read_object(ref) for _,ref in store.view().references('contexts')]
        assert any('Autonomous scientific revision request' in json.dumps(row) for row in contexts)
        assert not any('Human revision request' in json.dumps(row) for row in contexts)
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'
