"""Generic local drafts, complete repair candidates and bounded assembly reopening."""
from copy import deepcopy
import pytest
from edara.agent.proposal_composition import CompositeOutputExhausted
from edara.agent.proposal_part_contract import PartContractError
from test_generic_experiment_contracts import parts_v2


def setup(*, fault=None):
    a, e, model, port, args = parts_v2(fault=fault)
    port.parts_version = 'v3'
    model.drafts = []
    def save(record, *, receipt=None):
        from edara.agent.skill_contracts import canonical_sha256
        model.drafts.append((deepcopy(record), deepcopy(receipt)))
        return canonical_sha256(record)
    model.save_proposal_draft = save
    return a, e, model, port, args


def test_v3_complete_parts_share_first_and_final_contract():
    _, _, model, port, args = setup()
    result = port.design_experiment_parts(**args)
    assert result.composition['implementation'] == 'proposal-parts/v3'
    assert len(model.requests) == len(model.drafts) == 6
    assert all(d['status'] == 'validated' for d, _ in model.drafts)
    assert all('structural_contract' in r['output_contract'] for r in model.requests)


def test_v3_repair_has_full_candidate_source_and_error_history():
    def fault(node, request, payload):
        if node == 'core' and request['inputs']['composition']['attempt'] < 3:
            payload['schema_version'] = 'wrong-outer-schema'
    _, _, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    repair = model.requests[2]['inputs']
    assert repair['previous_error']['unvalidated_candidate']['schema_version'] == 'wrong-outer-schema'
    assert repair['previous_error']['candidate_source_call_id'] == 'fixture-call-2'
    assert len(repair['error_history']) == 2
    assert result.composition['extra_attempts'] == 2
    assert [d['status'] for d, _ in model.drafts[:3]] == ['unvalidated','unvalidated','validated']


def test_v3_step_identifier_rejected_before_frozen_procedures():
    def fault(node, request, payload):
        if node == 'execution':
            payload['procedure_manifest'][0]['step_id'] = 'invalid step id'
    _, _, model, port, args = setup(fault=fault)
    with pytest.raises(CompositeOutputExhausted, match='three cumulative'):
        port.design_experiment_parts(**args)
    assert not any(r['operation'] == 'proposal.composition.procedures' for r in model.requests)
    assert all('/procedure_manifest/0/step_id' in r['inputs']['previous_error']['diagnostic']
        for r in model.requests if r['operation']=='proposal.composition.execution' and 'previous_error' in r['inputs'])


def test_v3_assembly_routes_owner_and_preserves_unrelated_receipts(monkeypatch):
    import edara.agent.proposal_part_contract as contract
    original = contract.diagnose_assembled
    def diagnostic(body, **kwargs):
        if body['expected_artifacts'][0]['contents'] == 'cross-field conflict':
            return [dict(path='/expected_artifacts/0/contents', code='fixture_cross_field',
                message='The artifact contents conflict with the complete execution definition.', owner='execution', kind='structural')]
        return original(body, **kwargs)
    monkeypatch.setattr(contract, 'diagnose_assembled', diagnostic)
    def fault(node, request, payload):
        if node == 'execution' and request['inputs']['composition']['attempt']==1:
            payload['expected_artifacts'][0]['contents'] = 'cross-field conflict'
    _, _, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    for kind in ('core','analysis','protocol','items'):
        assert sum(r['operation']=='proposal.composition.'+kind for r in model.requests)==1
    rows=[r for r in result.composition['attempts'] if r['node_id']=='execution']
    assert [r['attempt'] for r in rows]==[1,2]
    assert any(d['status']=='invalidated' and d['node_id']=='execution' for d,_ in model.drafts)
    repaired=next(r for r in model.requests if r['operation']=='proposal.composition.execution' and 'previous_error' in r['inputs'])
    assert repaired['inputs']['previous_error']['assembly_repair']


def test_v3_reopening_never_resets_leaf_limit(monkeypatch):
    import edara.agent.proposal_part_contract as contract
    def diagnostic(body, **kwargs):
        return [dict(path='/expected_artifacts/0/contents', code='fixture_conflict', message='Repeated complete conflict.', owner='execution', kind='structural')]
    monkeypatch.setattr(contract, 'diagnose_assembled', diagnostic)
    _, _, model, port, args = setup()
    with pytest.raises(CompositeOutputExhausted, match='three cumulative'):
        port.design_experiment_parts(**args)
    assert [r['inputs']['composition']['attempt'] for r in model.requests
        if r['operation']=='proposal.composition.execution']==[1,2,3]


def test_v3_unowned_assembly_error_stops_without_guessing(monkeypatch):
    import edara.agent.proposal_part_contract as contract
    monkeypatch.setattr(contract,'diagnose_assembled',lambda body,**kw:[dict(
        path='/',code='unknown',message='Unclassified final consumer error.',owner=None,kind='structural')])
    _, _, model, port, args=setup()
    with pytest.raises(CompositeOutputExhausted,match='unowned'):
        port.design_experiment_parts(**args)
    assert len(model.requests)==6



def test_v3_split_success_is_reused_through_later_assembly_repair(monkeypatch):
    import edara.agent.proposal_part_contract as contract
    original = contract.diagnose_assembled
    def diagnostic(body, **kwargs):
        if body['expected_artifacts'][0]['contents'] == 'cross-field conflict':
            return [dict(path='/expected_artifacts/0/contents', code='fixture_cross_field',
                message='Repair only the conflicting artifact contents.', owner='execution', kind='structural')]
        return original(body, **kwargs)
    monkeypatch.setattr(contract, 'diagnose_assembled', diagnostic)
    def fault(node, request, payload):
        if node == 'items/0':
            return 'truncate'
        if node == 'execution' and request['inputs']['composition']['attempt'] == 1:
            payload['expected_artifacts'][0]['contents'] = 'cross-field conflict'
    _, original_experiment, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    nodes = [r['inputs']['composition']['node_id'] for r in model.requests]
    assert [node for node in nodes if node.startswith('items/')] == ['items/0', 'items/0/0', 'items/0/1']
    assert nodes.count('execution') == 2
    item_attempts = [r for r in result.composition['attempts'] if r['node_id'].startswith('items/')]
    assert [r['status'] for r in item_attempts] == ['truncated', 'completed', 'completed']
    assert all(r['attempt'] == 1 for r in item_attempts)
    assert result.payload['subject_api']['items'] == original_experiment['subject_api']['items']
    assert len(result.receipts) == len(model.requests)
    assert sum(u['model_calls'] for u in result.usages) == len(model.requests)
    assert sum(u['cost_microusd'] for u in result.usages) == len(model.requests)


def test_v3_assembly_repair_rejects_unreported_changes_on_every_retry(monkeypatch):
    import edara.agent.proposal_part_contract as contract
    original = contract.diagnose_assembled
    def diagnostic(body, **kwargs):
        if body['expected_artifacts'][0]['contents'] == 'cross-field conflict':
            return [dict(path='/expected_artifacts/0/contents', code='fixture_cross_field',
                message='Repair only the conflicting artifact contents.', owner='execution', kind='structural')]
        return original(body, **kwargs)
    monkeypatch.setattr(contract, 'diagnose_assembled', diagnostic)
    def fault(node, request, payload):
        if node != 'execution':
            return
        if request['inputs']['composition']['attempt'] == 1:
            payload['expected_artifacts'][0]['contents'] = 'cross-field conflict'
        else:
            # Attempt three repeats the new candidate. It must still be compared
            # with the original accepted part, never the rejected second answer.
            payload['assets'][0]['identity'] = 'Unauthorised alternative scientific asset'
    _, original_experiment, model, port, args = setup(fault=fault)
    with pytest.raises(CompositeOutputExhausted, match='three cumulative') as caught:
        port.design_experiment_parts(**args)
    attempts = [r for r in caught.value.composition['attempts'] if r['node_id'] == 'execution']
    assert [r['status'] for r in attempts] == ['completed', 'invalid', 'invalid']
    assert all('outside its reported structural diagnostics' in r['error'] for r in attempts[1:])
    requests = [r for r in model.requests if r['operation'] == 'proposal.composition.execution']
    last_repair = requests[2]['inputs']['previous_error']
    assert last_repair['unvalidated_candidate']['assets'][0]['identity'] == 'Unauthorised alternative scientific asset'
    assert last_repair['repair_baseline']['unvalidated_candidate']['assets'][0]['identity'] == original_experiment['assets'][0]['identity']
    drafts = [d for d, _ in model.drafts if d['node_id'] == 'execution']
    assert [d['status'] for d in drafts] == ['validated', 'invalidated', 'unvalidated', 'unvalidated']


def test_v3_indivisible_leaf_grows_only_with_confirmed_truncation():
    def fault(node, request, payload):
        if node == 'core' and request['inputs']['composition']['attempt'] < 3:
            return 'truncate'
    _, _, model, port, args = setup(fault=fault)
    result = port.design_experiment_parts(**args)
    rows = [r for r in result.composition['attempts'] if r['node_id']=='core']
    assert [r['requested_max_tokens'] for r in rows]==[32768,65536,131072]
    assert result.composition['extra_attempts']==2
    assert model.requests[1]['inputs']['previous_error']['unvalidated_candidate'] is None
