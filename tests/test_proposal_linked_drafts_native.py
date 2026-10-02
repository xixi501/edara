"""Focused v5 linked-revision journal checks and unresolved generic regressions."""
from copy import deepcopy
import json

import pytest
import native_proposal_fixture as f
from edara.agent.contracts import canonical_json_bytes
from edara.agent.proposal_composition import CORE, ANALYSIS, EXECUTION
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY, EXPERIMENT_DESIGN_CAPABILITY
from edara.agent.proposal_drafts import COLLECTION
from edara.agent.store_v2 import ObjectRef
from edara.agent.skill_contracts import canonical_sha256
from test_agent_native_proposal import advance_to
from test_agent_proposal_composition_native import configure_root, composition_records
from test_proposal_local_drafts_native import bind_v3


PATCHES = {
    'revision_hypothesis': {'mechanism': 'A deterministic correction suppresses accumulated measurement error.'},
    'revision_method': {'formalism': 'x_next = base(x) + 0.5 * residual(x); reset to the recorded input.'},
}


def revision_manifest(issues):
    return dict(changed_fields=dict(hypothesis=['mechanism'], method=['formalism'],
        experiment=sorted(CORE | ANALYSIS | EXECUTION | {'subject_api'})),
        responses=[dict(issue_id=i['issue_id'], response='Specify a deterministic correction and test its measured effect.')
            for i in issues], reason='Resolve the declared intervention ambiguity.')


def configure_v3(monkeypatch):
    from edara.agent.proposal_drafts import CODEC, validate_transition
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CODEC))
    monkeypatch.setattr(f, 'VALIDATORS', f.VALIDATORS | {'proposal_drafts': validate_transition})
    configure_root(monkeypatch, allocation=True)
    initialize = f.initialize_task
    def with_catalog(store, root):
        from edara.agent.task_state import CAPSULE_SCHEMA
        from test_subject_api import _subject_runtime_config
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['subject_api'] = dict(schema_version='edara.subject-api-catalog/v1',
            ports={'subject': _subject_runtime_config()})
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        initialize(store, root)
    monkeypatch.setattr(f, 'initialize_task', with_catalog)


def bind_revision(loop, transports, monkeypatch, manifest, *, interrupt=False, version="v3"):
    parts = bind_v3(loop, transports, monkeypatch, manifest=manifest, version=version)
    parts.experiment['analysis_plan']['question'] = 'Does the fixed correction reduce the declared error?'
    transport = transports[0]
    original_response = transport.response
    def response(prompt):
        request = json.loads(prompt)
        node = request.get('inputs', {}).get('composition', {}).get('node_id')
        if node in PATCHES:
            payload = deepcopy(PATCHES[node])
            if version == 'v4' and node == 'revision_hypothesis' and request['inputs']['composition']['attempt'] == 1:
                payload['mechanism'] = []
            return payload
        return original_response(prompt)
    monkeypatch.setattr(transport, 'response', response)
    if interrupt:
        save = transport.journal.save_response
        def save_response(call_id, raw, *, usage):
            from edara.agent.research_memory import context_query
            request = transport.journal.store.read_object(ObjectRef.parse(transport.journal.record(call_id)['request_ref']))
            node = json.loads(context_query(request)).get('inputs', {}).get('composition', {}).get('node_id')
            result = save(call_id, raw, usage=usage)
            if node == 'revision_method':
                transport.interrupt = True
            return result
        monkeypatch.setattr(transport.journal, 'save_response', save_response)
    return parts


@pytest.mark.parametrize("parts_version", ["v3", "v4"], ids=["legacy-v5", "current-v6"])
def test_native_linked_patches_restart_and_replay(tmp_path, monkeypatch, parts_version):
    configure_v3(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transports = f.setup(store, initialize=True)
        bind_v3(loop, transports, monkeypatch, version=parts_version)
        policy.transport.decision_transform = lambda view, action, decision: (
            decision | {'experiment_commitment': loop._draft_fixture_commitment}
            if action.get('experiment_commitment_schema') else decision)
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        transports[1].delegate.design_findings = [dict(rule_id='experiment_unidentifiable', evidence_ids=[],
            message='Clarify the intervention mechanism and its deterministic implementation.')]
        loop.step(created_at=f.NOW, policy_model=policy)
        advance_to(loop, policy, DESIGN_REVISE_CAPABILITY)
        from edara.agent.turn_state import pending_turn
        turn = pending_turn(store.view())
        inputs = loop.kernel.prepare_native_invocation(view=store.view(), capability_id=DESIGN_REVISE_CAPABILITY,
            plan_node_id=turn['selected_action']['plan_node_id']).inputs
        skill = loop.registry.resolve(DESIGN_REVISE_CAPABILITY)
        original = {name: skill.workspace.read_json(inputs[key]) for name, key in (
            ('hypothesis', 'candidate_sha256'), ('method', 'method_sha256'), ('experiment', 'experiment_plan_sha256'))}
        ledger = skill.workspace.read_json(inputs['ledger_sha256'])
        manifest = revision_manifest([i for i in ledger['issues'] if i['status'] == 'open'])
        bind_revision(loop, transports, monkeypatch, manifest, interrupt=True, version=parts_version)
        with pytest.raises(InterruptedError):
            loop.step(created_at=f.NOW, policy_model=policy)
        prepared = next(row for _, ref in store.view().references('skill_invocations')
            if (row := store.read_object(ref))['invocation']['capability_id'] == DESIGN_REVISE_CAPABILITY)
        assert prepared['skill_spec']['skill_version'] == ('v6' if parts_version == 'v4' else 'v5')
        invocation_id = prepared['invocation']['invocation_id']
        saved_calls = {k for k, _ in store.view().references('model_calls')}
        saved_drafts = {k for k, ref in store.view().references(COLLECTION)
            if store.read_object(ref)['invocation_id'] == invocation_id}
        assert {store.view().get(COLLECTION, k)['node_id'] for k in saved_drafts} == {'revision_manifest', 'revision_hypothesis'}
    with f.open_store(tmp_path) as store:
        loop, policy, transports = f.setup(store)
        bind_revision(loop, transports, monkeypatch, manifest, version=parts_version)
        loop.step(created_at=f.NOW, policy_model=policy)
        revision = next(r for r in composition_records(store) if r['operation'] == 'revise_linked_design')
        assert revision['implementation'] == 'proposal-parts/' + parts_version
        prefix = ['revision_manifest', 'revision_hypothesis'] + (['revision_hypothesis'] if parts_version == 'v4' else [])
        assert [r['node_id'] for r in revision['attempts']] == prefix + [
            'revision_method', 'core', 'core', 'analysis', 'protocol', 'items/0', 'execution', 'procedures/0']
        assert revision['extra_attempts'] == (2 if parts_version == 'v4' else 1)
        assert transports[0].sends == 7
        assert len({k for k, _ in store.view().references('model_calls')} - saved_calls) == 7
        assert saved_drafts <= {k for k, _ in store.view().references(COLLECTION)}
        from edara.agent.execution_state import read_skill_executions
        execution = next(e for e in read_skill_executions(store.view())
            if e['skill_invocation']['capability_id'] == DESIGN_REVISE_CAPABILITY)
        outputs = execution['skill_result']['outputs']
        skill = loop.registry.resolve(DESIGN_REVISE_CAPABILITY)
        revised = {name: skill.workspace.read_json(outputs[key]) for name, key in (
            ('hypothesis', 'revised_candidate_sha256'), ('method', 'revised_method_sha256'),
            ('experiment', 'revised_experiment_sha256'))}
        assert revised['hypothesis']['mechanism'] == PATCHES['revision_hypothesis']['mechanism']
        assert revised['method']['formalism'] == PATCHES['revision_method']['formalism']
        assert revised['hypothesis']['assumptions'] == original['hypothesis']['assumptions']
        assert revised['method']['mechanism'] == original['method']['mechanism']
        assert revised['method']['candidate_sha256'] == canonical_sha256(revised['hypothesis'])
        assert revised['experiment']['candidate_sha256'] == canonical_sha256(revised['hypothesis'])
        assert revised['experiment']['method_sha256'] == canonical_sha256(revised['method'])
        assert revised['experiment']['analysis_plan']['question'] != original['experiment']['analysis_plan']['question']
        if parts_version == 'v4':
            from edara.agent.output_context import scientific_prompt
            core_call = next(r['call_id'] for r in revision['attempts'] if r['node_id'] == 'core')
            call = store.view().get('model_calls', core_call)
            request = store.read_object(ObjectRef.parse(call['request_ref']))
            upstream = json.loads(scientific_prompt(store.view(), request))['inputs']['dependencies']['upstream']
            assert upstream == dict(candidate=revised['hypothesis'], method=revised['method'])
            drafts = [store.read_object(ref) for _, ref in store.view().references(COLLECTION)
                if store.read_object(ref)['invocation_id'] == invocation_id
                and store.read_object(ref)['node_id'] == 'revision_hypothesis']
            assert sorted(d['status'] for d in drafts) == ['unvalidated', 'validated']
            invalid = next(d for d in drafts if d['status'] == 'unvalidated')
            assert invalid['candidate'] == {'mechanism': []}
            assert any(i['path'] == '/mechanism' and i['owner'] == 'revision_hypothesis' for i in invalid['diagnostics'])
        for part in ('core', 'analysis', 'protocol', 'items/0', 'execution', 'procedures/0'):
            assert any(r['node_id'] == part for r in revision['attempts'])
        before_verify = {k for k, _ in store.view().references('model_calls')}
        assert store.verify()['verdict'] == 'passed'
        assert {k for k, _ in store.view().references('model_calls')} == before_verify
        advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=f.NOW, policy_model=policy)
        assert transports[1].sends == 1
        assert not store.view().references('subject_calls')
        assert store.verify()['verdict'] == 'passed'


def pure_linked(*, invalid_first_patch=False, parts_version="v3"):
    from test_generic_experiment_contracts import parts_v2
    from test_agent_proposal_composition import PartsModel
    from edara.agent.research_contracts import build_research_model_call
    import proposal_fixture
    a, e, old, port, _ = parts_v2()
    class LinkedModel(PartsModel):
        def call_proposal_part(self, *, system, prompt, max_tokens):
            request = json.loads(prompt)
            node = request['inputs']['composition']['node_id']
            if node not in PATCHES:
                return super().call_proposal_part(system=system, prompt=prompt, max_tokens=max_tokens)
            self.requests.append(request)
            self.call_ids.append('fixture-call-' + str(len(self.requests)))
            self.last_request_max_tokens = max_tokens
            payload = deepcopy(getattr(self, 'patch_payloads', {}).get(node, PATCHES[node]))
            if invalid_first_patch and node == 'revision_hypothesis' and request['inputs']['composition']['attempt'] == 1:
                payload['mechanism'] = []
            self.last_receipt = build_research_model_call(role='research_proposer',
                endpoint_id=proposal_fixture.PROPOSER_IDENTITY['provider_endpoint_id'],
                configured_model=proposal_fixture.PROPOSER_IDENTITY['model_id'],
                response_model=proposal_fixture.PROPOSER_IDENTITY['model_id'],
                request_sha256=canonical_sha256(dict(system=system, prompt=prompt)), response_sha256=canonical_sha256(payload),
                input_tokens=10, output_tokens=20, cost_status='priced', cost_microusd=1,
                pricing_source='fixture', status='completed')
            self.last_usage = dict(cost_microusd=1, executor_calls=1, model_calls=1, network_requests=1)
            return payload, self.last_receipt, self.last_usage
    issues = [dict(issue_id='generic-intervention-issue')]
    model = LinkedModel(e, fault=old.fault, manifest=revision_manifest(issues))
    port.model, port.parts_version = model, parts_version
    return model, port, dict(candidate=a['candidate'], method=a['method'], experiment=e,
        issues=issues, strategy='revise_method', subject_api_catalog=['subject'])


def test_legacy_v5_experiment_generation_lacks_revised_upstream():
    # Preserve the historical input contract. The original failing regressions
    # are recorded in 06/06a XML before the explicit new version was added.
    model, port, inputs = pure_linked()
    port.revise_linked_parts(**inputs)
    generated = next(r for r in model.requests if r['operation'] == 'proposal.composition.core')
    visible = json.dumps(generated['inputs'])
    assert PATCHES['revision_hypothesis']['mechanism'] not in visible
    assert PATCHES['revision_method']['formalism'] not in visible


def test_legacy_v5_invalid_patch_stops_only_at_final_consumer():
    from edara.agent.proposal_composition import CompositeOutputExhausted
    model, port, inputs = pure_linked(invalid_first_patch=True)
    with pytest.raises(CompositeOutputExhausted, match='Assembled linked revision.*Hypothesis mechanism'):
        port.revise_linked_parts(**inputs)
    patches = [r for r in model.requests if r['operation'] == 'proposal.composition.revision_hypothesis']
    assert len(patches) == 1
    assert any(r['operation'] == 'proposal.composition.procedures' for r in model.requests)


def test_v6_experiment_generation_receives_complete_revised_upstream():
    from edara.agent.exploration_design import revise_linked_design
    model, port, inputs = pure_linked(parts_version='v4')
    result = port.revise_linked_parts(**inputs)
    _, expected = revise_linked_design(**{k:inputs[k] for k in ('candidate','method','experiment','issues')}, payload=result.payload)
    generated = next(r for r in model.requests if r['operation'] == 'proposal.composition.core')
    assert generated['inputs']['dependencies']['upstream'] == dict(candidate=expected['hypothesis'], method=expected['method'])


def test_v6_invalid_upstream_field_is_repaired_before_downstream_generation():
    model, port, inputs = pure_linked(invalid_first_patch=True, parts_version='v4')
    result = port.revise_linked_parts(**inputs)
    patches = [r for r in model.requests if r['operation'] == 'proposal.composition.revision_hypothesis']
    assert len(patches) == 2
    assert patches[1]['inputs']['previous_error']['unvalidated_candidate'] == {'mechanism': []}
    assert result.payload['hypothesis'] == PATCHES['revision_hypothesis']
    assert [r['inputs']['composition']['node_id'] for r in model.requests[:4]] == [
        'revision_manifest','revision_hypothesis','revision_hypothesis','revision_method']
    assert sum(r['operation']=='proposal.composition.core' for r in model.requests)==1


def test_v6_hypothesis_only_patch_rebinds_method_without_new_model_call():
    from edara.agent.exploration_design import revise_linked_design
    model, port, inputs = pure_linked(parts_version='v4')
    model.manifest['changed_fields']['method'] = []
    result = port.revise_linked_parts(**inputs)
    assert not any(r['operation']=='proposal.composition.revision_method' for r in model.requests)
    _, expected = revise_linked_design(**{k:inputs[k] for k in ('candidate','method','experiment','issues')},payload=result.payload)
    core = next(r for r in model.requests if r['operation']=='proposal.composition.core')
    assert core['inputs']['dependencies']['upstream'] == dict(candidate=expected['hypothesis'],method=expected['method'])



def test_v6_changed_upstream_invalidates_all_parts_even_with_identical_core(monkeypatch):
    import edara.agent.exploration_design as linked
    import edara.agent.proposal_part_contract as contract
    from edara.errors import ArtifactValidationError
    model, port, inputs = pure_linked(parts_version='v4')
    original_call = model.call_proposal_part
    original_final = linked.revise_linked_design
    original_diagnose = contract.diagnose_linked
    original_mechanism = PATCHES['revision_hypothesis']['mechanism']
    repaired_mechanism = 'A deterministic correction suppresses measurement error under the recorded initialization.'
    drafts = []
    def save(record, *, receipt=None):
        drafts.append(deepcopy(record))
        return canonical_sha256(record)
    model.save_proposal_draft = save
    def responding(**kwargs):
        request = json.loads(kwargs['prompt'])
        if request['inputs']['composition']['node_id'] == 'revision_hypothesis':
            attempt = request['inputs']['composition']['attempt']
            model.patch_payloads = {'revision_hypothesis': {'mechanism': original_mechanism if attempt == 1 else repaired_mechanism}}
        return original_call(**kwargs)
    monkeypatch.setattr(model, 'call_proposal_part', responding)
    def final(**kwargs):
        if kwargs['payload']['hypothesis']['mechanism'] == original_mechanism:
            raise ArtifactValidationError('Fixture cross-field representation conflict in the hypothesis mechanism.')
        return original_final(**kwargs)
    def diagnose(**kwargs):
        if kwargs['payload']['hypothesis']['mechanism'] == original_mechanism:
            return [dict(path='/mechanism', code='fixture_structural_conflict',
                message='Correct this field under the recorded initialization.', owner='revision_hypothesis', kind='structural')]
        return original_diagnose(**kwargs)
    monkeypatch.setattr(linked, 'revise_linked_design', final)
    monkeypatch.setattr(contract, 'diagnose_linked', diagnose)
    result = port.revise_linked_parts(**inputs)
    assert len(model.requests) == len(result.receipts) == 17
    assert result.composition['extra_attempts'] == 8
    for node in ('revision_hypothesis', 'revision_method', 'core', 'analysis', 'protocol', 'items/0', 'execution', 'procedures/0'):
        rows = [r for r in result.composition['attempts'] if r['node_id'] == node]
        assert [r['attempt'] for r in rows] == [1, 2]
    for node in ('core', 'analysis', 'protocol', 'items/0', 'execution', 'procedures/0'):
        rows = [r for r in model.requests if r['inputs']['composition']['node_id'] == node]
        assert rows[0]['inputs']['dependencies']['upstream'] != rows[1]['inputs']['dependencies']['upstream']
        states = [r['status'] for r in drafts if r['node_id'] == node]
        assert states == ['validated', 'invalidated', 'validated']
    cores = [r for r in drafts if r['node_id'] == 'core' and r['status'] == 'validated']
    assert cores[0]['candidate'] == cores[1]['candidate']
