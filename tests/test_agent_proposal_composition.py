from copy import deepcopy
import json

import pytest

import proposal_fixture
from edara.agent.proposal_composition import (
    CORE, ANALYSIS, EXECUTION, CompositeOutputExhausted, validate_composition,
)
from edara.agent.proposal_model_ports import ProposalModelProposer
from edara.agent.research_contracts import build_research_model_call
from edara.agent.research_memory import ContextBudgetExceeded
from edara.agent.store_v2 import digest


class PartsModel:
    """Deterministic model adapter; all fault responses retain real test receipts."""
    def __init__(self, experiment, *, fault=None, manifest=None):
        self.experiment = deepcopy(experiment)
        self.fault = fault
        self.manifest = manifest
        self.requests, self.call_ids = [], []
        self.last_receipt = self.last_usage = None
        self.last_request_max_tokens = None

    def call_proposal_part(self, *, system, prompt, max_tokens):
        request = json.loads(prompt)
        self.requests.append(request)
        self.call_ids.append('fixture-call-' + str(len(self.requests)))
        self.last_request_max_tokens = max_tokens
        node = request['inputs']['composition']['node_id']
        kind = node.split('/')[0]
        e = self.experiment
        if kind == 'core':
            payload = {k: e[k] for k in CORE | {'upgrade_conditions', 'execution_target'}}
            payload['scientific_manifest'] = dict(conditions=[dict(condition_id=row['condition_id'], definition=row['instruction'])
                for row in e['subject_api']['conditions']], sampling=dict(unit_of_analysis=e['analysis_plan']['unit_of_analysis'],
                planned_item_count=len(e['subject_api']['items'])),
                measurements=[{k: row[k] for k in ('metric', 'definition')} for row in e['measurements']])
        elif kind == 'analysis':
            payload = {k: e[k] for k in ANALYSIS}
        elif kind == 'protocol':
            payload = dict(protocol={k: v for k, v in e['subject_api'].items()
                if k not in {'items', 'metrics', 'repetitions', 'stop_conditions'}},
                item_manifest=[dict(item_id=x['item_id'], instruction=x['prompt'], ground_truth_rule='Known fixture truth')
                    for x in e['subject_api']['items']])
        elif kind == 'items':
            by_id = {x['item_id']: x for x in e['subject_api']['items']}
            payload = dict(items=[by_id[x['item_id']] for x in request['inputs']['work']])
        elif kind == 'execution':
            payload = {k: e[k] for k in EXECUTION if k != 'procedures'}
            payload['procedure_manifest'] = [{k: x[k] for k in ('step_id', 'operation', 'depends_on', 'outputs')}
                | dict(instruction=x['procedure']) for x in e['procedures']]
        elif kind == 'procedures':
            by_id = {x['step_id']: x for x in e['procedures']}
            payload = dict(procedures=[by_id[x['step_id']] for x in request['inputs']['work']])
        elif kind == 'revision_manifest':
            payload = self.manifest
        else:
            raise AssertionError(kind)
        payload = deepcopy(payload)
        action = None if self.fault is None else self.fault(node, request, payload)
        receipt = build_research_model_call(role='research_proposer',
            endpoint_id=proposal_fixture.PROPOSER_IDENTITY['provider_endpoint_id'],
            configured_model=proposal_fixture.PROPOSER_IDENTITY['model_id'],
            response_model=proposal_fixture.PROPOSER_IDENTITY['model_id'],
            request_sha256=digest(dict(system=system, prompt=prompt)), response_sha256=digest(payload),
            input_tokens=10, output_tokens=20, cost_status='priced', cost_microusd=1,
            pricing_source='fixture', status='completed')
        usage = dict(cost_microusd=1, executor_calls=1, model_calls=1, network_requests=1)
        self.last_receipt, self.last_usage = receipt, usage
        if action == 'truncate':
            raise ContextBudgetExceeded('fixture truncation', management=dict(cause='output_truncated'))
        return payload, receipt, usage


def setup(*, item_count=4, fault=None, manifest=None):
    w = proposal_fixture.MemoryWorkspace()
    a = proposal_fixture._joint_base_artifacts(w)
    e = deepcopy(a['experiment'])
    e.update(execution_target='subject_api', upgrade_conditions=['Upgrade if the local comparison is unresolved.'])
    e['subject_api'] = dict(schema_version='edara.subject-api-experiment/v1', protocol='independent',
        prompt_template='Judge the supplied material.', materials=['Synthetic fixed materials.'],
        items=[dict(item_id=f'item-{n}', prompt=f'Synthetic item {n}', ground_truth=n % 2) for n in range(item_count)],
        conditions=[dict(condition_id='baseline', instruction='Answer directly.')],
        agents=[dict(agent_id='agent-one', port='subject', role_prompt='Judge the item.')], rounds=1,
        shared_initial_judgments=False, random_parameters=dict(temperature=0, max_tokens=256, json_mode=True,
        request_options={}), **{k: e[k] for k in ('metrics', 'repetitions', 'stop_conditions')})
    from edara.agent.proposal_contracts import build_experiment_plan
    from edara.agent.store_v2 import StateRef
    e = build_experiment_plan(**{k: v for k, v in e.items() if k not in {'plan_id', 'schema_version'}},
        experiment_scope='exploratory', scope_reason='Bound the local uncertainty.',
        source_state_ref=StateRef('proposal-composition-fixture', 1, '1' * 64).as_dict(),
        scope_state_ref_sha256='2' * 64, policy_view_sha256='3' * 64)
    model = PartsModel(e, fault=fault, manifest=manifest)
    port = ProposalModelProposer(model, proposal_fixture.PROPOSER_IDENTITY)
    arguments = dict(candidate=a['candidate'], method=a['method'], subject_api_catalog=['subject'],
        experiment_scope='exploratory', scope_reason='Bound the local uncertainty.')
    return a, e, model, port, arguments


def test_complete_parts_have_exact_coverage_and_no_final_rewrite():
    _, e, model, port, args = setup()
    result = port.design_experiment_parts(**args)
    assert result.payload == {k: e[k] for k in CORE | ANALYSIS | EXECUTION |
        {'subject_api', 'execution_target', 'upgrade_conditions'}}
    assert [r['operation'] for r in model.requests] == [
        'proposal.composition.' + x for x in ('core', 'analysis', 'protocol', 'items', 'execution', 'procedures')]
    assert len(result.receipts) == len(result.usages) == 6
    assert sum(u['model_calls'] for u in result.usages) == 6
    assert result.composition['recovery_call_ids'] == []
    validate_composition(result.composition)


def test_truncated_list_splits_before_increasing_output_and_preserves_prefix():
    def fault(node, request, payload):
        return 'truncate' if node == 'items/0' else None
    _, _, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    calls = result.composition['attempts']
    assert [(r['node_id'], r['requested_max_tokens']) for r in calls if r['node_id'].startswith('items')] == [
        ('items/0', 32768), ('items/0/0', 32768), ('items/0/1', 32768)]
    assert result.composition['recovery_call_ids'] == ['fixture-call-4']
    assert result.composition['extra_attempts'] == 2
    assert sum(r['operation'] == 'proposal.composition.core' for r in model.requests) == 1
    assert len(result.payload['subject_api']['items']) == 4


def test_indivisible_leaf_uses_bounded_increases_without_losing_receipts():
    def fault(node, request, payload):
        return 'truncate' if node == 'items/0' and request['inputs']['composition']['attempt'] < 3 else None
    _, _, _, port, args = setup(item_count=1, fault=fault)
    result = port.design_experiment_parts(**args)
    rows = [r for r in result.composition['attempts'] if r['node_id'] == 'items/0']
    assert [r['requested_max_tokens'] for r in rows] == [32768, 65536, 131072]
    assert len(result.composition['recovery_call_ids']) == 2
    assert len(result.receipts) == 8


def test_wrong_source_batch_is_corrected_as_complete_json_with_feedback():
    def fault(node, request, payload):
        if node == 'items/0' and request['inputs']['composition']['attempt'] == 1:
            payload['items'][0]['item_id'] = 'wrong-source'
    _, _, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    repairs = [r for r in model.requests if 'previous_error' in r['inputs']]
    assert len(repairs) == 1
    assert repairs[0]['inputs']['previous_error']['status'] == 'invalid'
    assert result.composition['extra_attempts'] == 1
    assert result.payload['subject_api']['items'][0]['item_id'] == 'item-0'


def test_three_leaf_failures_terminate_and_preserve_diagnostic_composition():
    _, _, model, port, args = setup(item_count=1, fault=lambda n, r, p: 'truncate' if n == 'items/0' else None)
    with pytest.raises(CompositeOutputExhausted) as failure:
        port.design_experiment_parts(**args)
    assert len(model.requests) == 6
    assert len(failure.value.composition['recovery_call_ids']) == 3
    assert 'proposal_composition_exhausted' in failure.value.errors


def test_split_tree_cannot_reset_twelve_extra_call_allowance():
    def fault(node, request, payload):
        if node.startswith('items') and len(request['inputs']['work']) > 1:
            return 'truncate'
    _, _, _, port, args = setup(item_count=12, fault=fault)
    with pytest.raises(CompositeOutputExhausted) as failure:
        port.design_experiment_parts(**args)
    assert failure.value.composition['extra_attempts'] == 12


def test_linked_analysis_patch_does_not_regenerate_unchanged_groups():
    manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements']),
        responses=[dict(issue_id='issue-one', response='Clarify the analysis.')], reason='Resolve the analysis issue.')
    a, e, model, port, _ = setup(manifest=manifest)
    model.experiment['analysis_plan']['question'] = 'Revised analysis question.'
    result = port.revise_linked_parts(candidate=a['candidate'], method=a['method'], experiment=e,
        issues=[dict(issue_id='issue-one')], strategy='revise_experiment')
    assert [r['operation'] for r in model.requests] == ['proposal.composition.revision_manifest', 'proposal.composition.analysis']
    assert result.payload['hypothesis'] is result.payload['method'] is None
    assert set(result.payload['experiment']) == ANALYSIS
    assert e['analysis_plan']['question'] != result.payload['experiment']['analysis_plan']['question']


def test_revision_manifest_cannot_omit_dependent_analysis_and_subject_fields():
    manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['metrics']),
        responses=[dict(issue_id='issue-one', response='Change metric.')], reason='Change metric.')
    a, e, model, port, _ = setup(manifest=manifest)
    with pytest.raises(CompositeOutputExhausted):
        port.revise_linked_parts(candidate=a['candidate'], method=a['method'], experiment=e,
            issues=[dict(issue_id='issue-one')], strategy='revise_experiment')
    assert len(model.requests) == 3
    assert all(r['operation'] == 'proposal.composition.revision_manifest' for r in model.requests)

@pytest.mark.parametrize('defect', ['sample_count', 'condition_id', 'condition_definition', 'measurement_definition'])
def test_shared_scientific_manifest_cannot_drift(defect):
    def fault(node, request, payload):
        if node == 'protocol' and defect == 'sample_count':
            payload['item_manifest'].pop()
        elif node == 'protocol' and defect == 'condition_id':
            payload['protocol']['conditions'][0]['condition_id'] = 'undeclared-arm'
        elif node == 'protocol' and defect == 'condition_definition':
            payload['protocol']['conditions'][0]['instruction'] = 'A different experiment arm.'
        elif node == 'analysis' and defect == 'measurement_definition':
            payload['measurements'][0]['definition'] = 'A different metric definition.'
    _, _, model, port, args = setup(fault=fault)
    with pytest.raises(CompositeOutputExhausted):
        port.design_experiment_parts(**args)
    assert not any(r['operation'] == 'proposal.composition.items' for r in model.requests)


def test_oversized_procedure_manifest_stops_before_paid_expansion():
    def fault(node, request, payload):
        if node == 'execution':
            row = payload['procedure_manifest'][0]
            payload['procedure_manifest'] = [dict(row, step_id=f'step-{n}', depends_on=[]) for n in range(65)]
    _, _, model, port, args = setup(fault=fault)
    with pytest.raises(CompositeOutputExhausted):
        port.design_experiment_parts(**args)
    assert not any(r['operation'] == 'proposal.composition.procedures' for r in model.requests)


def test_state_errors_are_never_classified_as_model_output_corrections():
    from edara.agent.store_v2 import StateStoreError
    def fault(node, request, payload):
        raise StateStoreError('fixture source binding mismatch')
    _, _, model, port, args = setup(fault=fault)
    with pytest.raises(StateStoreError, match='source binding'):
        port.design_experiment_parts(**args)
    assert len(model.requests) == 1


@pytest.mark.parametrize('defect', ['seeds', 'depends_on', 'changed_fields'])
def test_malformed_list_members_use_bounded_structural_repair(defect):
    manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements']),
        responses=[dict(issue_id='issue-one', response='Clarify analysis.')], reason='Clarify analysis.')
    def fault(node, request, payload):
        if defect == 'seeds' and node == 'core':
            payload['seeds'] = [{}]
        elif defect == 'depends_on' and node == 'execution':
            payload['procedure_manifest'][0]['depends_on'] = [{}]
        elif defect == 'changed_fields' and node == 'revision_manifest':
            payload['changed_fields']['experiment'] = [{}]
    a, e, model, port, args = setup(fault=fault, manifest=manifest)
    with pytest.raises(CompositeOutputExhausted):
        if defect == 'changed_fields':
            port.revise_linked_parts(candidate=a['candidate'], method=a['method'], experiment=e,
                issues=[dict(issue_id='issue-one')], strategy='revise_experiment')
        else:
            port.design_experiment_parts(**args)
    assert sum('previous_error' in r['inputs'] for r in model.requests) == 2


@pytest.mark.parametrize('shared_change', ['unit', 'definition'])
def test_analysis_revision_can_authorize_new_shared_definitions(shared_change):
    from edara.agent.proposal_composition import scientific_manifest_from_base
    manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements']),
        responses=[dict(issue_id='issue-one', response='Fix the analysis definition.')], reason='Fix the analysis definition.')
    a, e, model, port, _ = setup(manifest=manifest)
    shared = scientific_manifest_from_base(e)
    if shared_change == 'unit':
        shared['sampling']['unit_of_analysis'] = 'Paired item-level observations within each condition.'
        model.experiment['analysis_plan']['unit_of_analysis'] = shared['sampling']['unit_of_analysis']
    else:
        shared['measurements'][0]['definition'] = 'Mean absolute error computed over complete paired observations only.'
        model.experiment['measurements'][0]['definition'] = shared['measurements'][0]['definition']
    manifest['scientific_manifest'] = shared
    result = port.revise_linked_parts(candidate=a['candidate'], method=a['method'], experiment=e,
        issues=[dict(issue_id='issue-one')], strategy='revise_experiment')
    assert [r['operation'] for r in model.requests] == ['proposal.composition.revision_manifest', 'proposal.composition.analysis']
    assert set(result.payload['experiment']) == ANALYSIS
    assert result.payload['experiment']['analysis_plan']['unit_of_analysis'] == shared['sampling']['unit_of_analysis']
    assert result.payload['experiment']['measurements'][0]['definition'] == shared['measurements'][0]['definition']


def test_native_expanded_leaf_format_repair_keeps_original_truncation_evidence(tmp_path, monkeypatch):
    import base64
    import native_proposal_fixture as native
    from test_agent_proposal_composition_native import configure_root, bind_parts, composition_records
    from test_agent_native_proposal import advance_to
    from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.research_memory import context_query
    from edara.agent.contracts import canonical_json_bytes
    configure_root(monkeypatch)
    with native.open_store(tmp_path, create=True) as store:
        loop, policy, transports = native.setup(store, initialize=True)
        parts = bind_parts(loop, transports, monkeypatch)
        def fault(node, request, payload):
            if node == 'core' and request['inputs']['composition']['attempt'] == 2:
                payload['seeds'] = [-1]
        parts.fault = fault
        save = transports[0].journal.save_response
        def save_with_truncation(call_id, raw, *, usage):
            request = store.read_object(ObjectRef.parse(transports[0].journal.record(call_id)['request_ref']))
            prompt = json.loads(context_query(request))
            part = prompt.get('inputs', {}).get('composition', {})
            if part.get('node_id') == 'core' and part.get('attempt') == 1:
                envelope = json.loads(raw)
                body = json.loads(base64.b64decode(envelope['provider_response_base64']))
                body['choices'][0]['finish_reason'] = 'length'
                envelope['provider_response_base64'] = base64.b64encode(canonical_json_bytes(body)).decode()
                raw = canonical_json_bytes(envelope)
            return save(call_id, raw, usage=usage)
        monkeypatch.setattr(transports[0].journal, 'save_response', save_with_truncation)
        advance_to(loop, policy, EXPERIMENT_DESIGN_CAPABILITY)
        loop.step(created_at=native.NOW, policy_model=policy)
        record, = composition_records(store)
        rows = [r for r in record['attempts'] if r['node_id'] == 'core']
        assert [r['actual_max_tokens'] for r in rows] == [32768, 65536, 65536]
        assert [r['status'] for r in rows] == ['truncated', 'invalid', 'completed']
        for row in rows[1:]:
            call = store.view().get('model_calls', row['call_id'])
            request = store.read_object(ObjectRef.parse(call['request_ref']))
            assert request['parameter_adjustment']['source_call_id'] == rows[0]['call_id']
        assert store.verify()['verdict'] == 'passed'


def test_malformed_revision_issue_identity_is_bounded_structural_failure():
    manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=['analysis_plan', 'measurements']),
        responses=[dict(issue_id={'wrong': 'type'}, response='Clarify the analysis.')], reason='Resolve the issue.')
    a, e, model, port, _ = setup(manifest=manifest)
    with pytest.raises(CompositeOutputExhausted):
        port.revise_linked_parts(candidate=a['candidate'], method=a['method'], experiment=e,
            issues=[dict(issue_id='issue-one')], strategy='revise_experiment')
    assert len(model.requests) == 3
    assert all(r['operation'] == 'proposal.composition.revision_manifest' for r in model.requests)
