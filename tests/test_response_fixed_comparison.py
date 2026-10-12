"""Fixed comparison duties reuse complete science, never partial reasoning text."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from edara.errors import ArtifactValidationError
from edara.agent import proposal_conditions as c, proposal_rubrics as rubrics
from edara.agent import proposal_condition_runtime as runtime
from edara.agent.proposal_model_ports import ProposalModelReviewer
from edara.agent.proposal_response_contract import describe_response, diagnose_response
from edara.agent.proposal_response_protocol import make_response_task, normalize_response
from edara.agent.output_feedback import ModelOutputError
from edara.agent.proposal_composition import PartCapacityUnavailable
from edara.agent.store_v2 import ObjectRef
from edara.agent.proposal_contracts import _digest as digest
from proposal_fixture import REVIEWER_IDENTITY, MemoryWorkspace, USAGE, _model_receipt
from test_condition_aware_runtime import CONFIG
from test_proposal_conditions import bundle, comparison_fields


def ref(kind, value):
    return ObjectRef('fixture', kind, 'fixture/v1', digest(value), len(json.dumps(value))).as_dict()


def material():
    anchor, evidence, candidates = bundle()
    inputs = runtime.comparison_inputs(anchor, evidence, candidates)
    fields = comparison_fields(anchor, evidence, candidates)
    response = {k: v for k, v in fields.items() if k in runtime.COMPARISON_FIELDS}
    package = c.comparison_package_id(anchor=anchor, evidence_view=evidence, candidates=candidates,
                                     rubrics=rubrics.configuration()['specification'])
    return inputs, response, package


def assessment_records(inputs, response, package):
    records = []
    for index, assessment in enumerate(response['assessments']):
        task = make_response_task(package_id=package, task_id='h'+str(index+1), attempt=0,
            hypothesis_set_sha256=digest(inputs['candidates']), candidate_sha256=assessment['candidate_sha256'])
        row = dict(body={'response_task': task}, payload={'assessments': [assessment]}, call_id='call-'+str(index),
            call={'request_ref': ref('model_request', index), 'response_ref': ref('model_response', index)})
        records.append(runtime.assessment_record(row, inputs=inputs, rubric_config=rubrics.configuration()))
    return records


@pytest.mark.parametrize('task_id', ['h1', 'h2'])
def test_single_assessment_uses_complete_common_schema_and_source_gate(task_id):
    inputs, response, package = material()
    records = assessment_records(inputs, response, package)
    index = int(task_id[1])-1
    task = records[index]['response_task']
    value = {'assessments': [deepcopy(response['assessments'][index])]}
    descriptor = describe_response('compare_hypotheses', inputs=inputs, rubrics=rubrics.configuration(), response_task=task)
    assert descriptor['output_schema']['properties']['assessments']['maxItems'] == 1
    assert not diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration(), response_task=task)['issues']
    value['assessments'][0]['checks'][0]['evidence_ids'] = ['evidence-foreign']
    assert diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration(), response_task=task)['issues']


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'foreign', 'stale', 'unresolved_conflict', 'fake_resolution'])
def test_joint_replacements_cannot_bypass_original_scientific_gate(defect):
    inputs, response, package = material()
    records = assessment_records(inputs, response, package)
    task = make_response_task(package_id=package, task_id='joint', attempt=0,
        hypothesis_set_sha256=digest(inputs['candidates']), dependency_refs=[ref('research_artifact', r) for r in records])
    value = dict({k: v for k, v in response.items() if k != 'assessments'}, assessment_replacements=[])
    assert not diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration(),
        response_task=task, assessment_records=records)['issues']
    replacement = dict(candidate_id=records[1]['assessment']['candidate_id'],
        assessment=deepcopy(records[1]['assessment']), rationale='Inspect the complete original source and target condition.')
    value['assessment_replacements'] = [replacement]
    if defect == 'missing': del value['assessment_replacements']
    if defect == 'duplicate': value['assessment_replacements'].append(deepcopy(replacement))
    if defect == 'foreign': replacement['candidate_id'] = 'hypothesis-foreign'
    if defect == 'stale': replacement['assessment']['candidate_sha256'] = 'f'*64
    if defect == 'unresolved_conflict': replacement['assessment']['checks'][0]['status'] = 'contradicted'
    if defect == 'fake_resolution': replacement['assessment']['checks'][0].update(status='contradicted',
        resolution='scope_restricted', resolution_basis=dict(field='claim', quote='Unwritten restriction'))
    assert diagnose_response('compare_hypotheses', value, inputs=inputs, rubrics=rubrics.configuration(),
        response_task=task, assessment_records=records)['issues']


def test_joint_explicit_full_row_change_preserves_original_artifacts():
    inputs, response, package = material()
    records = assessment_records(inputs, response, package)
    originals = deepcopy(records)
    changed = deepcopy(records[0]['assessment'])
    changed['criteria'][0]['rationale'] = 'The original source supports this narrower expected contribution.'
    value = dict({k: v for k, v in response.items() if k != 'assessments'}, assessment_replacements=[
        dict(candidate_id=changed['candidate_id'], assessment=changed, rationale='Reconcile original source with common criteria.')])
    answer = c.joint_response(value, records)
    runtime.build_comparison(answer, anchor=inputs['anchor'], view=inputs['evidence_view'],
        candidates=inputs['candidates'], rubric_config=rubrics.configuration())
    assert records == originals
    assert answer['assessments'] == [changed, originals[1]['assessment']]


class TaskModel:
    def __init__(self, rows, response, faults=None):
        self.rows, self.answer, self.faults = rows, response, faults or {}
        self.calls, self.previews, self.receipts, self.usages, self.call_ids = [], [], [], [], []
        self.transport = SimpleNamespace(journal=SimpleNamespace(store=SimpleNamespace(view=lambda: None)))
        self._operation_prefix = 'prepared'
    def proposal_response_contract_enabled(self): return True
    def proposal_response_recovery_enabled(self): return True
    def call_response_task(self, *, system, prompt, preview=False):
        body = json.loads(prompt)
        name, attempt = body['response_task']['task_id'], body['response_task']['attempt']
        if preview:
            self.previews.append((name, attempt))
            return {'parameters': {'max_tokens': 65536}}
        self.calls.append((name, attempt))
        fault = self.faults.get((name, attempt))
        if fault == 'capacity': raise PartCapacityUnavailable('Complete task input does not fit.')
        value = ({'assessments': [deepcopy(self.answer['assessments'][int(name[1])-1])]} if name != 'joint' else
            dict({k: deepcopy(v) for k, v in self.answer.items() if k != 'assessments'}, assessment_replacements=[]))
        if fault == 'verification': value['assessments'][0]['checks'][0]['verification'] = ''
        if fault == 'unrelated': value['assessments'][0]['criteria'][0]['rationale'] = 'Unrelated rewritten scientific judgment'
        if fault == 'invalid_json': value = None
        key = 'call-' + name + '-' + str(attempt)
        body['response_delivery'] = {'window_id': 'same-window'}
        row = dict(call_id=key, body=body, payload=value, classification={'kind': 'complete'},
            request={'parameters': {'max_tokens': 32768}, 'operation_id': 'previous:model:reviewer:0'},
            call={'phase': 'committed', 'request_ref': ref('model_request', body), 'response_ref': ref('model_response', value)})
        self.rows.append(row)
        receipt = _model_receipt(REVIEWER_IDENTITY, role='research_reviewer', label=key)
        self.receipts.append(receipt); self.usages.append(dict(USAGE)); self.call_ids.append(key)
        return deepcopy(value), receipt, dict(USAGE)


def fixture(monkeypatch, response=None, faults=None, saved=None):
    inputs, expected, package = material()
    response = response or expected
    rows = saved if saved is not None else [dict(call_id='original', body={}, payload=None,
        classification={'kind': 'reasoning_only_truncated'}, request={'parameters': {'max_tokens': 32768}},
        call={'phase': 'committed'})]
    model = TaskModel(rows, response, faults)
    monkeypatch.setattr(runtime, 'comparison_history', lambda model, candidates: deepcopy(model.rows))
    def no_growth(*args): raise PartCapacityUnavailable('No authorized full growth')
    monkeypatch.setattr(runtime, 'require_growth_authorization', no_growth)
    reviewer = ProposalModelReviewer(model, REVIEWER_IDENTITY, rubrics=rubrics.configuration(), condition_aware_proposal=CONFIG)
    skill = SimpleNamespace(reviewer=reviewer, workspace=MemoryWorkspace())
    return skill, model, inputs


def execute(skill, inputs):
    return runtime.fixed_comparison(skill, anchor=inputs['anchor'], evidence_view=inputs['evidence_view'],
        candidates=inputs['candidates'], parents={})


def test_fixed_tasks_select_second_with_same_inputs_and_no_helper(monkeypatch):
    skill, model, inputs = fixture(monkeypatch)
    answer, artifacts, usage = execute(skill, inputs)
    assert model.calls == [('h1', 0), ('h2', 0), ('joint', 0)] and not model.previews
    assert answer['selected_candidate_id'] == inputs['candidates']['candidates'][1]['candidate_id']
    assert usage['model_calls'] == 3
    assert len(artifacts) == 5
    from edara.agent.proposal_evidence_v5 import model_input
    assert all(row['body']['inputs'] == dict(inputs, evidence_view=model_input(inputs['evidence_view'])) for row in model.rows[1:])


def test_targeted_repair_changes_only_diagnosed_field(monkeypatch):
    skill, model, inputs = fixture(monkeypatch, faults={('h1', 0): 'verification'})
    assert execute(skill, inputs)[0]['outcome'] == 'selected'
    assert model.calls == [('h1', 0), ('h1', 1), ('h2', 0), ('joint', 0)]
    repair = model.rows[2]['body']['response_repair']
    assert repair['previous_output']['assessments'][0]['checks'][0]['verification'] == ''
    assert repair['diagnostic']['issues']


def test_unrelated_rewrite_cannot_be_accepted_and_other_task_still_completes(monkeypatch):
    skill, model, inputs = fixture(monkeypatch, faults={('h1', 0): 'verification', ('h1', 1): 'unrelated'})
    with pytest.raises(ModelOutputError, match='fixed_comparison_incomplete'): execute(skill, inputs)
    assert model.calls == [('h1', 0), ('h1', 1), ('h2', 0)]
    assert len(model.rows) == 4


def test_capacity_failure_is_not_repeated_and_completed_piece_survives_reopen(monkeypatch, tmp_path):
    skill, model, inputs = fixture(monkeypatch, faults={('h2', 0): 'capacity'})
    with pytest.raises(ModelOutputError) as failure: execute(skill, inputs)
    assert 'completed_assessment_refs' in failure.value.errors
    assert model.calls == [('h1', 0), ('h2', 0)]
    original = runtime.assessment_record(model.rows[1], inputs=inputs, rubric_config=rubrics.configuration())
    path = tmp_path/'saved-journal.json'
    path.write_text(json.dumps(model.rows), encoding='utf-8')
    reopened, resumed, inputs = fixture(monkeypatch, saved=json.loads(path.read_text(encoding='utf-8')))
    answer, artifacts, usage = execute(reopened, inputs)
    assert resumed.calls == [('h2', 0), ('joint', 0)]
    assert digest(original) in artifacts and usage['model_calls'] == 2
    assert answer['outcome'] == 'selected'


def test_complete_invalid_json_regenerates_without_inventing_scientific_draft(monkeypatch):
    skill, model, inputs = fixture(monkeypatch, faults={('h1', 0): 'invalid_json'})
    assert execute(skill, inputs)[0]['outcome'] == 'selected'
    body = model.rows[2]['body']
    assert body['response_attempt']['diagnostic_paths'] == ['/']
    assert body['response_repair'] == dict(mode='regenerate_invalid_json', source_response_ref=model.rows[1]['call']['response_ref'])
    assert 'previous_output' not in body['response_repair']
