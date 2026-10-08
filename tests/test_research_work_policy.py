"""Development work admission uses source progress rather than small call quotas."""
from copy import deepcopy
import json
import pytest
from edara.agent.research_work_policy import POLICY, request_progress, admit
from edara.agent.proposal_composition import PartCapacityUnavailable, validate_composition
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.proposal_review_v3 import ReviewRunner, validate_dossier
from test_proposal_parts_v6 import fixture
from test_proposal_review_v3 import setup, inputs


def development_parts(**kwargs):
    experiment, model, port, args, calls = fixture(**kwargs)
    port.parts_version = 'v7'
    model.research_work_policy = lambda: deepcopy(POLICY)
    port.dependency_reviewer.model.research_work_policy = lambda: deepcopy(POLICY)
    return experiment, model, port, args, calls


def development_review(**kwargs):
    model, port = setup(**kwargs)
    port.review_version = 'v4'
    model.research_work_policy = lambda: deepcopy(POLICY)
    return model, port


def test_first_time_source_work_can_exceed_both_legacy_quotas():
    def fits(**request):
        return len(decode_inputs(json.loads(request['prompt'])['inputs']).get('source_packet', [])) <= 1
    experiment, model, port, args, calls = development_parts(fits=fits)
    result = port.design_experiment_parts(**args)
    assert result.payload['procedures'] == experiment['procedures']
    assert result.composition['schema_version'] == 'edara.proposal-composition/v4'
    assert result.composition['extra_attempts'] > 12
    assert max(r['attempt'] for r in result.composition['attempts']) > 3
    assert all(r['contract_version'] == 'edara.proposal-part-contract/v5' for r, _ in model.drafts)
    validate_composition(result.composition)


def test_unchanged_coverage_rejection_stops_without_paid_repetition():
    _, model, port, args, calls = development_parts(reject=True)
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        port.design_experiment_parts(**args)
    assert len(calls) == 3
    assert not any(r['node_id'].startswith('procedures/') for r, _ in model.drafts)


def test_many_original_readings_reach_real_final_judgment():
    model, port = development_review(read_bytes=400)
    result = ReviewRunner(port, inputs()).run()
    assert len(model.call_ids) > 13
    assert result.dossier['schema_version'] == 'edara.proposal-review-dossier/v2'
    assert model.requests[-1]['operation'] == 'proposal.review.final'
    validate_dossier(result.dossier)


def test_same_failed_format_repair_is_not_paid_again():
    def fault(request, payload):
        if request['operation'] == 'proposal.review.read':
            payload['records'] = []
    model, port = development_review(fault=fault)
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        ReviewRunner(port, inputs()).run()
    assert len(model.call_ids) == 2


def test_new_counterevidence_is_preserved_without_being_treated_as_no_progress():
    _, port = development_review(findings=True)
    result = ReviewRunner(port, inputs()).run()
    assert result.issues
    validate_dossier(result.dossier)


def test_rebatching_does_not_erase_atomic_work_identity():
    common = dict(lineage='fixed', role='proposer', purpose='declaration', bindings={'source':'same'}, action='repair')
    left = request_progress(identities=['a'], **common)
    right = request_progress(identities=['b'], **common)
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        admit(request_progress(identities=['a','b'], **common), [dict(work_progress=left),dict(work_progress=right)])


def test_fewer_obligations_and_changed_wording_do_not_reset_failed_remedy():
    common = dict(lineage='fixed', role='proposer', purpose='part', identities=['analysis'], bindings={'original':'same'}, action='repair_fields')
    prior = request_progress(**common, obligations=[dict(path='/a',code='invalid',message='first wording'),dict(path='/b',code='invalid')])
    current = request_progress(**common, obligations=[dict(path='/a',code='invalid',message='changed wording')])
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        admit(current,[dict(work_progress=prior)])


def test_different_packet_declaration_does_not_refresh_same_source_work():
    common = dict(lineage='fixed', role='scientific_reviewer', purpose='coverage', bindings={'design':'same'}, action='coverage')
    item = {'a':{'step_ids':['collect']},'b':{'step_ids':['analyse']}}
    prior = request_progress(**common, identities=['a','b'],per_item=item)
    current = request_progress(**common, identities=['a'],per_item={'a':item['a']})
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        admit(current,[dict(work_progress=prior)])


def test_invalid_dependency_output_has_one_concrete_format_remedy():
    _, model, port, args, calls = development_parts(malformed=True)
    with pytest.raises(PartCapacityUnavailable, match='development_no_progress'):
        port.design_experiment_parts(**args)
    assert len(calls) == 2
    failed = [r for r,_ in model.drafts if r.get('purpose') == 'dependency_declaration']
    assert len(failed) == 2 and all(r['status'] == 'unvalidated' for r in failed)
    assert len(failed[-1]['error_history']) == 2


def test_truncated_packet_can_split_without_refreshing_atomic_identity():
    _, model, port, args, _ = development_parts()
    original = model.fault
    def fault(node, request, payload):
        result = original(node, request, payload)
        return 'truncate' if node == 'items/0' else result
    model.fault = fault
    result = port.design_experiment_parts(**args)
    rows = result.composition['attempts']
    parent = next(r for r in rows if r['node_id'] == 'items/0')
    children = [r for r in rows if r['node_id'].startswith('items/0/')]
    assert parent['status'] == 'truncated' and children
    assert set(parent['work_progress']['work_ids']) == set().union(*(set(r['work_progress']['work_ids']) for r in children))
    validate_composition(result.composition)


def test_development_review_keeps_complete_fields_and_object_sources():
    from edara.agent.proposal_review_v3 import build_materials
    original = inputs()
    original['research_goal_sources'] = [dict(source_ref=dict(kind='artifact',sha256='a'*64),
        value=dict(text='Keep the original nonlocal qualification.', unknown={'full':True}))]
    sources = build_materials(original, whole_fields=True)
    by_path = {s['path']:s['value'] for s in sources}
    assert by_path['/research_goal_sources/0'] == original['research_goal_sources'][0]
    assert by_path['/experiment/analysis_plan'] == original['experiment']['analysis_plan']
    assert by_path['/evidence_view/counterevidence/0'] == original['evidence_view']['counterevidence'][0]


def test_new_batch_member_cannot_hide_an_unchanged_failed_duty():
    common = dict(lineage='fixed',role='proposer',purpose='declaration',bindings={'source':'same'},action='repair')
    prior = request_progress(identities=['a'],**common)
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(request_progress(identities=['a','new'],**common),[dict(work_progress=prior)])


def test_actual_reading_record_can_require_multiple_coverage_calls():
    model,port = development_review(read_bytes=100000)
    original = model.context_fits
    def fits(**messages):
        request = json.loads(messages['prompt'])
        if request['operation'] == 'proposal.review.coverage':
            reading = request['inputs']['reading_record']
            return len(reading['records']) <= 2 or all(r['assessment'] == 'x' for r in reading['records'])
        return original(**messages)
    model.context_fits = fits
    result = ReviewRunner(port,inputs()).run()
    dossier = result.dossier
    assert len(dossier['batches']) == 1
    assert len(dossier['coverage_batches']) > 1
    assert [i for b in dossier['coverage_batches'] for i in b] == [s['source_id'] for s in dossier['sources']]
    validate_dossier(dossier)
    damaged = deepcopy(dossier);damaged['coverage_batches'].pop()
    from edara.errors import ArtifactValidationError
    with pytest.raises(ArtifactValidationError,match='unread'):
        validate_dossier(damaged)


def test_dependency_truncation_uses_actual_authorized_output_expansion():
    from edara.agent.research_memory import ContextBudgetExceeded
    _,model,port,args,_ = development_parts()
    original = model.call_proposal_part
    limits = []
    def generate(**kwargs):
        result = original(**kwargs)
        if json.loads(kwargs['prompt'])['operation'].endswith('dependency_declaration'):
            limits.append(kwargs['max_tokens'])
            if len(limits) < 3:
                raise ContextBudgetExceeded('fixture truncation', management={'cause':'output_truncated'})
        return result
    model.call_proposal_part = generate
    result = port.design_experiment_parts(**args)
    assert limits == [32768,65536,131072]
    rows = [r for r in result.composition['attempts'] if r.get('purpose') == 'dependency_declaration']
    assert [r['actual_max_tokens'] for r in rows] == limits
    validate_composition(result.composition)


def test_engineering_request_failure_keeps_its_original_diagnostic():
    from edara.agent.store_v2 import StateStoreError
    model,port = development_review()
    def unavailable(**kwargs):
        raise StateStoreError('frozen source mismatch before dispatch')
    model.call_proposal_review = unavailable
    with pytest.raises(StateStoreError,match='frozen source mismatch before dispatch'):
        ReviewRunner(port,inputs()).run()
    assert model.call_ids == []
