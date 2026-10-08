"""Source completeness, independent coverage, and inherited v6 limits."""
from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import proposal_dependency_views as views
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.proposal_parts_v6 import OwnedRunner, projected_inputs
from edara.agent.proposal_composition import CompositeOutputExhausted, PartCapacityUnavailable, validate_composition
from edara.agent.proposal_model_ports import ProposalModelReviewer
from edara.agent.skill_contracts import canonical_sha256 as digest
from edara.agent.store_v2 import StateStoreError
from test_proposal_parts_v5 import owned_fixture
import proposal_fixture


def fixture(*, reject=False, malformed=False, fits=None):
    artifacts, experiment, model, port, args = owned_fixture()
    original = model.call_proposal_part
    calls = []
    def respond(target, *, system, prompt, max_tokens=32768):
        body = json.loads(prompt); logical = decode_inputs(body['inputs'])
        coverage = body['operation'].endswith('dependency_coverage')
        source_ids = [r['source_id'] for r in logical['source_packet']]
        payload = dict(checked_ids=source_ids, issues=([dict(source_id=source_ids[0], reason='Missing consumer.')] if reject else [])) if coverage else dict(bindings=[
            dict(source_id=key, scope='global', step_ids=[], requires=[]) for key in source_ids])
        if malformed and not coverage:
            payload = {'bindings': []}
        target.call_ids.append(('review-' if coverage else 'declaration-') + str(len(calls)))
        calls.append(deepcopy(body))
        from edara.agent.research_contracts import build_research_model_call
        target.last_receipt = build_research_model_call(role='research_reviewer' if coverage else 'research_proposer',
            endpoint_id=port.identity['provider_endpoint_id'], configured_model=port.identity['model_id'],
            response_model=port.identity['model_id'], request_sha256=digest(dict(system=system, prompt=prompt)),
            response_sha256=digest(payload), input_tokens=10, output_tokens=20, cost_status='priced',
            cost_microusd=1, pricing_source='fixture', status='completed')
        target.last_usage = dict(cost_microusd=1, executor_calls=1, model_calls=1, network_requests=1)
        target.last_request_max_tokens = max_tokens
        return payload, target.last_receipt, target.last_usage
    def generate(**kwargs):
        if json.loads(kwargs['prompt'])['operation'].endswith('dependency_declaration'):
            return respond(model, **kwargs)
        return original(**kwargs)
    model.call_proposal_part = generate
    model.context_fits = fits or (lambda **kw: True)
    reviewer_model = SimpleNamespace(call_ids=[], last_receipt=None, last_usage=None,
        context_fits=model.context_fits, save_proposal_draft=model.save_proposal_draft)
    reviewer_model.call = lambda **kwargs: respond(reviewer_model, **kwargs)
    reviewer_model.call_proposal_part = lambda **kwargs: respond(reviewer_model, **kwargs)
    port.parts_version = 'v6'
    port.dependency_reviewer = ProposalModelReviewer(reviewer_model, port.identity)
    return experiment, model, port, args, calls


def test_v6_keeps_science_and_independent_source_coverage():
    experiment, model, port, args, calls = fixture()
    result = port.design_experiment_parts(**args)
    assert result.payload['procedures'] == experiment['procedures']
    assert [r['operation'] for r in calls] == ['proposal.composition.dependency_declaration', 'proposal.composition.dependency_coverage']
    assert result.composition['extra_attempts'] == 2
    validate_composition(result.composition)
    records = [r for r, _ in model.drafts]
    assert all(r['contract_version'] == 'edara.proposal-part-contract/v4' for r in records)
    coverage = next(r for r in records if r['purpose'] == 'dependency_coverage')
    assert coverage['role'] == 'scientific_reviewer'
    assert coverage['accounting_owner'] == 'execution'
    declaration = next(r for r in records if r['purpose'] == 'dependency_declaration')
    assert declaration['attempt'] == 2
    procedure = next(r for r in records if r['node_id'].startswith('procedures/'))
    authority = procedure['authority_inputs']
    outgoing = decode_inputs(projected_inputs(authority))
    assert outgoing['composition']['dependencies_sha256'] == digest(authority['dependencies'])
    assert outgoing['task_view']['dependencies_sha256'] == digest(authority['dependencies'])
    assert 'dependency_proofs' not in outgoing


def test_missing_source_or_forged_coverage_cannot_build_task_view():
    _, model, port, args, _ = fixture()
    port.design_experiment_parts(**args)
    record = next(r for r, _ in model.drafts if r['node_id'].startswith('procedures/'))
    authority = record['authority_inputs']
    inv = views.inventory(authority['original_inputs'], authority['dependencies'])
    proofs = deepcopy(authority['dependency_proofs'])
    proofs[0]['declaration']['bindings'].pop()
    with pytest.raises(StateStoreError, match='exact source packet'):
        views.task_view(inv, proofs, [authority['work'][0]['step_id']])


def test_rejected_coverage_never_dispatches_procedures():
    _, model, port, args, calls = fixture(reject=True)
    with pytest.raises(PartCapacityUnavailable, match='coverage rejected'):
        port.design_experiment_parts(**args)
    assert len(calls) == 4
    assert [r['attempt'] for r, _ in model.drafts if r.get('purpose') == 'dependency_declaration'] == [2, 3]
    assert all(not r['node_id'].startswith('procedures/') for r, _ in model.drafts)


def test_invalid_declaration_spends_existing_execution_attempt():
    _, model, port, args, calls = fixture(malformed=True)
    with pytest.raises(CompositeOutputExhausted, match='invalid or truncated') as caught:
        port.design_experiment_parts(**args)
    rows = caught.value.composition['attempts']
    assert rows[-1]['accounting_owner'] == 'execution'
    assert rows[-1]['attempt'] == 2
    assert rows[-1]['status'] == 'invalid'
    assert caught.value.composition['extra_attempts'] == 1
    assert len(calls) == 1


def test_packet_count_is_checked_before_any_auxiliary_charge():
    def fit(**request):
        body = json.loads(request['prompt'])
        logical = decode_inputs(body['inputs'])
        return len(logical.get('source_packet', [])) <= 1
    _, model, port, args, calls = fixture(fits=fit)
    with pytest.raises(PartCapacityUnavailable, match='generation allowance'):
        port.design_experiment_parts(**args)
    assert calls == []
    assert next(r for r, _ in model.drafts if r['node_id'] == 'execution')['attempt'] == 1


def source_fixture(topic='seedlings'):
    steps = [dict(step_id='collect', operation='collect', depends_on=[], outputs=['raw'], instruction='Preserve all raw data.'),
        dict(step_id='analyse', operation='analyse', depends_on=['collect'], outputs=['result'], instruction='Apply the frozen rule.')]
    dependencies = dict(upstream={'topic': topic}, scientific_manifest={'limits': 'Retain contradictory evidence.'},
        design=dict(research_question=topic, analysis_plan={'rule': 'paired'}, measurements=[{'metric': 'm', 'definition': 'complete'}],
            subject_api={'protocol': 'independent', 'items': [{'item_id': 'i', 'prompt': topic}]},
            future_scientific_boundary='Never generalize beyond the observed population.'),
        execution_manifest=dict(procedure_manifest=steps, assets=[], resource_requirements=[], expected_artifacts=[],
            future_execution_boundary='Stop when the instrument is unavailable.'))
    inv = views.inventory({'topic': topic}, dependencies)
    rows = [dict(source_id=row['source_id'], scope='steps', step_ids=row['intrinsic_steps'] or ['analyse'], requires=[])
        for row in inv['sources']]
    return inv, rows


def proof(inv, rows):
    ids = [row['source_id'] for row in inv['sources']]
    return [dict(inventory_sha256=inv['inventory_sha256'], source_ids=ids,
        declaration={'bindings': rows}, coverage={'checked_ids': ids, 'issues': []})]


@pytest.mark.parametrize('topic', ['seedling light response', 'distributed cache eviction'])
def test_unknown_fields_and_nonlocal_limits_stay_global_across_topics(topic):
    inv, rows = source_fixture(topic)
    first = rows[0]
    first.update(scope='global', step_ids=[])
    result = views.task_view(inv, proof(inv, rows), ['collect'])
    assert result['global_dependencies']['design']['future_scientific_boundary'].startswith('Never generalize')
    assert result['global_dependencies']['execution_manifest']['future_execution_boundary'].startswith('Stop when')
    assert first['source_id'] in {row['source_id'] for row in result['selected_sources']}
    assert inv['global_dependencies']['upstream']['topic'] == topic


def test_task_view_takes_transitive_source_closure_without_changing_values():
    inv, rows = source_fixture()
    rows[0].update(step_ids=['collect'], requires=[rows[1]['source_id']])
    rows[1]['requires'] = [rows[2]['source_id']]
    result = views.task_view(inv, proof(inv, rows), ['collect'])
    by_id = {row['source_id']: row for row in inv['sources']}
    selected = {row['source_id']: row for row in result['selected_sources']}
    assert set(row['source_id'] for row in rows[:3]) <= set(selected)
    assert all(row == by_id[key] for key, row in selected.items())
    rows[2]['requires'] = [rows[0]['source_id']]
    cyclic = views.task_view(inv, proof(inv, rows), ['collect'])
    assert cyclic['selected_sources'] == result['selected_sources']


def test_declaration_rejects_unknown_source_and_removed_intrinsic_instruction():
    inv, rows = source_fixture()
    ids = [row['source_id'] for row in inv['sources']]
    wrong = deepcopy(rows);wrong[0]['requires'] = ['unknown']
    with pytest.raises(StateStoreError, match='invalid reference'):
        views.validate_declaration({'bindings': wrong}, inv, ids)
    wrong = deepcopy(rows)
    intrinsic = next(index for index, row in enumerate(inv['sources']) if row['intrinsic_steps'] == ['analyse'])
    wrong[intrinsic]['step_ids'] = ['collect']
    with pytest.raises(StateStoreError, match='complete frozen instruction'):
        views.validate_declaration({'bindings': wrong}, inv, ids)


def test_inherited_reviewer_capsule_supports_zero_new_reviewer_calls(monkeypatch):
    from edara.agent.proposal_composition_audit import SavedPartsModel
    from edara.agent.store_v2 import ObjectRef
    import edara.agent.model_budget_state as budget
    import edara.agent.research_revision as revision
    import edara.agent.research_context as research_context
    model = SavedPartsModel.__new__(SavedPartsModel)
    model.rows = {};model.role = 'scientific_reviewer';model.invocation = {'invocation_id': 'next'}
    request_ref = ObjectRef('run', 'model_request', 'request/v1', '1' * 64, 1)
    context_ref = ObjectRef('run', 'context_capsule', 'context/v1', '2' * 64, 1)
    identity = {'model_id': 'fixture'}
    capsule = {'role': 'scientific_reviewer', 'messages': [{'role': 'system', 'content': 'old'},
        {'role': 'user', 'content': json.dumps({'query': {}, 'sources': []})}]}
    objects = {request_ref.sha256: {'context_ref': context_ref.as_dict(), 'model_identity': identity}, context_ref.sha256: capsule}
    model.view = SimpleNamespace(read_object=lambda ref: objects[ref.sha256])
    model.proposal_repair_seed = lambda: {'entries': [{'row': {'role': 'scientific_reviewer'}, 'request_ref': request_ref.as_dict()}]}
    monkeypatch.setattr(budget, 'read_model_authorization', lambda view: {'roles': {'scientific_reviewer': {'identity': identity}}})
    monkeypatch.setattr(budget, 'context_budget_for_role', lambda view, role: {'input_limit': 120000})
    monkeypatch.setattr(revision, 'revision_system', lambda view, invocation, system, role: system)
    from edara.agent.research_memory import SOURCE_COLUMNS
    capsule['messages'][1]['content'] = json.dumps({'query': {}, 'source_columns': SOURCE_COLUMNS,
        'sources': [[0, 0, 'text', 'optional' * 20000, False], [1, 1, 'text', 'required', True]]})
    monkeypatch.setattr(budget, 'context_budget_for_role', lambda view, role: {'input_limit': 1000})
    coverage_checks = []
    monkeypatch.setattr(research_context, 'validate_source_coverage',
        lambda view, capsule, invocation: coverage_checks.append(invocation))
    assert model.context_fits(system='review', prompt='{"query":"complete"}')
    assert coverage_checks == ['next']
    capsule['role'] = 'proposer'
    with pytest.raises(StateStoreError, match='another role'):
        model.context_fits(system='review', prompt='{}')


def test_fourth_inherited_coverage_call_is_stopped_before_transport():
    _, _, port, _, calls = fixture()
    runner = OwnedRunner(port, 'design_experiment', {})
    request = {'authority': {'composition': {'role': 'scientific_reviewer', 'attempt': 4}}}
    with pytest.raises(PartCapacityUnavailable, match='allowance'):
        runner._aux_call(port.dependency_reviewer, request)
    assert calls == []


@pytest.mark.parametrize('invalid_declaration,extra,count', [(True, 2, 3), (False, 12, 2)])
def test_preflight_counts_invalid_declaration_and_missing_review(monkeypatch, invalid_declaration, extra, count):
    _, _, port, _, calls = fixture()
    runner = OwnedRunner(port, 'design_experiment', {})
    inv, rows = source_fixture()
    ids = [row['source_id'] for row in inv['sources']]
    runner.counts['execution'] = count;runner.extra = extra
    runner.auxiliary_cache['execution_dependencies/0'] = {'reusable': not invalid_declaration}
    monkeypatch.setattr(views, 'inventory', lambda inputs, dependencies: inv)
    monkeypatch.setattr(runner, 'plan_dependency_packets', lambda dependencies: (inv, [ids]))
    with pytest.raises(PartCapacityUnavailable, match='allowance'):
        runner.prepare_procedures({'procedure_manifest': []}, {})
    assert calls == []


def test_known_impossible_intrinsic_step_stops_before_dependency_calls():
    def fit(**request):
        return not json.loads(request['prompt'])['operation'].endswith('procedures')
    _, model, port, args, calls = fixture(fits=fit)
    with pytest.raises(PartCapacityUnavailable, match='global and intrinsic'):
        port.design_experiment_parts(**args)
    assert calls == []
