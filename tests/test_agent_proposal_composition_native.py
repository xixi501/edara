"""New Proposal contracts through real journal, science commit and replay audit."""
import base64
import json
from copy import deepcopy

import pytest
import native_proposal_fixture as f
from test_agent_native_proposal import advance_to
from test_agent_proposal_composition import PartsModel, setup as parts_fixture
from edara.agent.contracts import canonical_json_bytes
from edara.agent.proposal_skills import (EXPERIMENT_DESIGN_CAPABILITY, DESIGN_REVISE_CAPABILITY,
    MinimumExperimentDesignSkill, ProposalDesignReviseSkill)
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.agent.proposal_composition import SCHEMA


def configure_root(monkeypatch, *, allocation=False):
    initialize = f.initialize_task
    def initialize_parts(store, root):
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        auth['roles']['proposer'].update(request_input_token_bound=120000,
            request_output_token_bound=131072, max_input_tokens=20000000,
            max_output_tokens=2400000, max_calls=576, model_context_window=1048576,
            output_reserve=131072, safety_margin=512)
        root['budget_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        if allocation:
            root['hard_budget']['max_cost_microusd'] = 1000000
            specs = [MinimumExperimentDesignSkill(None, f.p.FakeProposer(), composite='v2').skill_spec]
            root['skill_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(specs)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize_parts)


def bind_parts(loop, transports, monkeypatch, *, truncate=False, interrupt=False, manifest=None, version='v1'):
    old = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
    model = old.proposer.model
    old.proposer.parts_version = version
    model.parameters['max_tokens'] = 32768
    loop.registry._skills[EXPERIMENT_DESIGN_CAPABILITY] = MinimumExperimentDesignSkill(
        old.workspace, old.proposer, composite='v2' if version == 'v2' else True)
    revise = loop.registry.resolve(DESIGN_REVISE_CAPABILITY)
    loop.registry._skills[DESIGN_REVISE_CAPABILITY] = ProposalDesignReviseSkill(
        revise.workspace, revise.proposer, composite='v2' if version == 'v2' else True)
    revise.proposer.parts_version = version
    if version == 'v2':
        from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, ProposalDesignReviewSkill
        review = loop.registry.resolve(DESIGN_REVIEW_CAPABILITY)
        loop.registry._skills[DESIGN_REVIEW_CAPABILITY] = ProposalDesignReviewSkill(
            review.workspace, review.reviewer, review.proposer_identity, execution_checks=True)
    _, experiment, _, _, _ = parts_fixture()
    parts = PartsModel(experiment, manifest=manifest)
    if version == 'v2':
        from test_generic_experiment_contracts import parts_v2
        parts = parts_v2()[2]
        parts.manifest = manifest
    transport = transports[0]
    original_response = transport.response
    def response(prompt):
        request = json.loads(prompt.split('\n<output_correction>', 1)[0])
        if request.get('operation', '').startswith('proposal.composition.'):
            return parts.call_proposal_part(system='fixture', prompt=prompt, max_tokens=32768)[0]
        return original_response(prompt)
    monkeypatch.setattr(transport, 'response', response)
    save = transport.journal.save_response
    def save_response(call_id, raw, *, usage):
        request = transport.journal.store.read_object(ObjectRef.parse(transport.journal.record(call_id)['request_ref']))
        from edara.agent.research_memory import context_query
        prompt = json.loads(context_query(request).split('\n<output_correction>', 1)[0])
        node = prompt.get('inputs', {}).get('composition', {}).get('node_id')
        if truncate and node == 'items/0':
            envelope = json.loads(raw)
            value = json.loads(base64.b64decode(envelope['provider_response_base64']))
            value['choices'][0]['finish_reason'] = 'length'
            envelope['provider_response_base64'] = base64.b64encode(canonical_json_bytes(value)).decode()
            raw = canonical_json_bytes(envelope)
        result = save(call_id, raw, usage=usage)
        if interrupt and node == 'items/0/0':
            transport.interrupt = True
        return result
    monkeypatch.setattr(transport.journal, 'save_response', save_response)
    return parts


def composition_records(store):
    return [store.read_object(ref) for _, ref in store.view().references('research_artifacts') if ref.object_schema == SCHEMA]


def test_native_parts_split_restart_commit_and_independent_review(tmp_path, monkeypatch):
    configure_root(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_parts(loop, transports, monkeypatch, truncate=True, interrupt=True)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        before = {key for key, _ in store.view().references('model_calls')}
        assert transports[0].sends >= 5
        assert not composition_records(store)
    with f.open_store(tmp_path) as store:
        loop, policy, transports = f.setup(store)
        bind_parts(loop, transports, monkeypatch, truncate=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        records = composition_records(store)
        assert len(records) == 1
        record = records[0]
        assert len(record['attempts']) == 8
        assert record['extra_attempts'] == 2
        assert len(record['recovery_call_ids']) == 1
        assert transports[0].sends == 3  # five saved answers, only three new requests
        assert len({key for key, _ in store.view().references('model_calls')} - before) == 3
        assert store.verify()['verdict'] == 'passed'
        from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transports[1].delegate.design_findings = [dict(rule_id='experiment_unidentifiable',
            evidence_ids=[], message='Clarify the primary analysis question.')]
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transports[1].sends == 1
        advance_to(loop, policy, DESIGN_REVISE_CAPABILITY)
        from edara.agent.turn_state import pending_turn
        turn = pending_turn(store.view())
        inputs = loop.kernel.prepare_native_invocation(view=store.view(), capability_id=DESIGN_REVISE_CAPABILITY,
            plan_node_id=turn['selected_action']['plan_node_id']).inputs
        skill = loop.registry.resolve(DESIGN_REVISE_CAPABILITY)
        original = skill.workspace.read_json(inputs['experiment_plan_sha256'])
        ledger = skill.workspace.read_json(inputs['ledger_sha256'])
        manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements']),
            responses=[dict(issue_id=i['issue_id'], response='Clarified the primary analysis question.')
                       for i in ledger['issues'] if i['status'] == 'open'], reason='Clarify the analysis question.')
        parts = bind_parts(loop, transports, monkeypatch, manifest=manifest)
        parts.experiment['analysis_plan']['question'] = 'Clarified primary analysis question.'
        loop.step(created_at=f.NOW, policy_model=policy)
        records = composition_records(store)
        assert len(records) == 2
        revision = next(r for r in records if r['operation'] == 'revise_linked_design')
        assert len(revision['attempts']) == 2
        from edara.agent.execution_state import read_skill_executions
        execution = next(e for e in reversed(read_skill_executions(store.view()))
                         if e['skill_invocation']['capability_id'] == DESIGN_REVISE_CAPABILITY)
        revised = skill.workspace.read_json(execution['skill_result']['outputs']['revised_experiment_sha256'])
        assert revised['subject_api'] == original['subject_api']
        assert revised['analysis_plan']['question'] != original['analysis_plan']['question']
        transports[1].delegate.design_findings = []
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transports[1].sends == 2
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def test_native_parts_tampered_composition_cannot_commit(tmp_path, monkeypatch):
    configure_root(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_parts(loop, transports, monkeypatch)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        skill = loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY)
        write = skill.workspace.write_json
        def tamper(value):
            if value.get('schema_version') == SCHEMA:
                value = deepcopy(value)
                value['attempts'][0]['dependencies_sha256'] = '0' * 64
            return write(value)
        monkeypatch.setattr(skill.workspace, 'write_json', tamper)
        with pytest.raises(StateStoreError, match='assembly or outputs'):
            loop.step(created_at=f.NOW, policy_model=policy)
        assert not composition_records(store)


@pytest.mark.parametrize('feedback_version', [None, 'explicit-contract/v1'])
def test_native_v2_parts_commit_and_preflight_review_replay(tmp_path, monkeypatch, feedback_version):
    configure_root(monkeypatch, allocation=True)
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        parts = bind_parts(loop, transports, monkeypatch, version='v2')
        loop.registry.resolve(EXPERIMENT_DESIGN_CAPABILITY).proposer.composition_feedback_version = feedback_version
        adapt = parts.fault
        def extra_field(node, request, payload):
            outcome = adapt(node, request, payload)
            if node == 'core' and request['inputs']['composition']['attempt'] == 1:
                payload['schema_version'] = 'full-artifact-not-part/v1'
            return outcome
        parts.fault = extra_field
        from test_experiment_commitment import commitment
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': commitment(collection_call_limit=50)}
            if action.get('experiment_commitment_schema') else decision)
        turn = advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        assert turn['policy_decision']['experiment_commitment']['collection_call_limit'] == 50
        loop.step(created_at=f.NOW, policy_model=policy)
        records = composition_records(store)
        assert len(records) == 1
        assert records[0]['implementation'] == 'proposal-parts/v2'
        core = [a for a in records[0]['attempts'] if a['node_id'] == 'core']
        assert [a['status'] for a in core] == ['invalid', 'completed']
        assert ('extra fields' in core[0]['error']) == (feedback_version is not None)
        from edara.agent.experiment_commitment import commitment_for_inputs
        from edara.agent.execution_state import read_skill_executions
        execution = next(e for e in reversed(read_skill_executions(store.view()))
                         if e['skill_invocation']['capability_id'] == EXPERIMENT_DESIGN_CAPABILITY)
        grant = commitment_for_inputs(store.view(), execution['skill_invocation']['inputs'])
        assert grant['turn_id'] == turn['turn_id']
        assert grant['commitment']['collection_call_limit'] == 50
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transports[1].sends == 1
        assert store.verify()['verdict'] == 'passed'
