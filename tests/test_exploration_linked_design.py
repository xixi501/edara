from copy import deepcopy
import json

import pytest

from edara.agent.exploration_design import (
    linked_revision_projection,
    linked_repair_inputs,
    linked_repair_output_projection,
    revise_linked_design,
    validate_linked_revision,
)
from edara.agent.proposal_skills import _HYPOTHESIS_MODEL_FIELDS, _METHOD_MODEL_FIELDS, _EXPERIMENT_MODEL_FIELDS
from edara.agent.skill_contracts import canonical_sha256
from edara.errors import ArtifactValidationError
from proposal_fixture import MemoryWorkspace, _complete_base_artifacts


def materials():
    workspace = MemoryWorkspace()
    base = _complete_base_artifacts(workspace)
    payload = dict(hypothesis={k:deepcopy(base['candidate'][k]) for k in _HYPOTHESIS_MODEL_FIELDS},
        method=None, experiment=None, responses=[{'issue_id':'original-issue', 'response':'Scope is now limited to a mechanism check.'}],
        reason='The available synthetic data cannot establish deployment quality.')
    payload['hypothesis']['scope'] = 'A synthetic mechanism check; no claim about deployed model quality.'
    return workspace, base, payload


def test_joint_projection_preserves_five_full_sized_scientific_fields():
    from edara.agent.exploration_design import PACKAGE_SCHEMA, validate_joint_package
    refs={'anchor_sha256','candidate_sha256','design_ledger_sha256','diagnostic_card_sha256',
          'evidence_view_sha256','experiment_plan_sha256','method_sha256'}
    projection='\n'.join(label+': '+'x'*4096 for label in
        ['Question','Local hypothesis','Method','Diagnostic','Decision'])
    body=dict(schema_version=PACKAGE_SCHEMA,projection=projection,**{key:'a'*64 for key in refs})
    value=dict(body,package_id='agent-proposal-'+canonical_sha256(body))
    assert validate_joint_package(value)['projection']==projection


def test_whole_revision_rebinds_unchanged_content_without_fabricated_review():
    workspace, base, payload = materials()
    original = deepcopy(workspace.values)
    record, revised = revise_linked_design(candidate=base['candidate'], method=base['method'],
        experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])
    assert workspace.values == original  # Candidate validation itself has no writes.
    assert record['changes'] == ['hypothesis']
    assert revised['method']['candidate_sha256'] == canonical_sha256(revised['hypothesis'])
    assert revised['method']['formalism'] == base['method']['formalism']
    assert revised['experiment']['method_sha256'] == canonical_sha256(revised['method'])
    assert record['base']['hypothesis'] == canonical_sha256(base['candidate'])
    assert not any('review' in key for key in record)
    assert validate_linked_revision(record) == record


def test_linked_revision_can_change_algorithm_inputs_and_procedures_together():
    _, base, payload = materials()
    payload['method'] = {k:deepcopy(base['method'][k]) for k in _METHOD_MODEL_FIELDS}
    payload['method']['inputs'] = ['Quantized state and declared calibration statistics; no online full-precision answer.']
    payload['experiment'] = {k:deepcopy(base['experiment'][k]) for k in _EXPERIMENT_MODEL_FIELDS if k in base['experiment']}
    payload['experiment']['claim'] = 'A local synthetic mechanism diagnostic with limited interpretation.'
    record, revised = revise_linked_design(candidate=base['candidate'], method=base['method'],
        experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])
    assert set(record['changes']) == {'hypothesis','method','experiment'}
    assert revised['method']['inputs'] == payload['method']['inputs']
    assert revised['experiment']['claim'] == payload['experiment']['claim']


def test_linked_revision_preserves_unchanged_optional_subject_api_fields():
    _, base, payload = materials()
    # Subject API routing is bound to the base experiment.  A revision of a
    # scientific field may omit these optional routing fields, but cannot lose
    # them or require the proposer to echo a large nested object.
    from test_subject_api import _collection_plan
    base['experiment']['execution_target'] = 'subject_api'
    base['experiment']['subject_api'] = _collection_plan(**{
        key: deepcopy(base['experiment'][key])
        for key in ('metrics', 'repetitions', 'stop_conditions')})
    payload['experiment'] = {k: deepcopy(base['experiment'][k])
        for k in _EXPERIMENT_MODEL_FIELDS
        if k in base['experiment'] and k not in {'execution_target', 'subject_api'}}
    payload['experiment']['claim'] = 'A revised local mechanism diagnostic.'
    original_payload = deepcopy(payload)
    record, revised = revise_linked_design(candidate=base['candidate'], method=base['method'],
        experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])
    assert 'experiment' in record['changes']
    assert revised['experiment']['execution_target'] == 'subject_api'
    assert revised['experiment']['subject_api'] == base['experiment']['subject_api']
    assert payload == original_payload


def test_linked_revision_syncs_subject_api_measurement_fields():
    _, base, payload = materials()
    from test_subject_api import _collection_plan
    base['experiment']['execution_target'] = 'subject_api'
    base['experiment']['subject_api'] = _collection_plan(**{
        key: deepcopy(base['experiment'][key])
        for key in ('metrics', 'repetitions', 'stop_conditions')})
    payload['experiment'] = {
        'metrics': ['new_metric'],
        'measurements': [
            {
                **base['experiment']['measurements'][0],
                'metric': 'new_metric',
            }
        ],
        'repetitions': base['experiment']['repetitions'] + 1,
        'stop_conditions': ['stop after the new diagnostic'],
    }
    _, revised = revise_linked_design(
        candidate=base['candidate'],
        method=base['method'],
        experiment=base['experiment'],
        payload=payload,
        issues=[{'issue_id': 'original-issue'}],
    )
    assert revised['experiment']['subject_api']['metrics'] == ['new_metric']
    assert revised['experiment']['subject_api']['repetitions'] == (
        base['experiment']['repetitions'] + 1
    )
    assert revised['experiment']['subject_api']['stop_conditions'] == [
        'stop after the new diagnostic'
    ]


def test_complete_method_formula_survives_linked_revision_and_binding():
    _, base, payload = materials()
    payload['method'] = {k:deepcopy(base['method'][k]) for k in _METHOD_MODEL_FIELDS}
    formula = 'Update x from the declared quantized state; never read the evaluation answer.\n' * 100
    payload['method']['formalism'] = formula.strip()
    record, revised = revise_linked_design(candidate=base['candidate'], method=base['method'],
        experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])
    assert len(formula) > 4096
    assert revised['method']['formalism'] == formula.strip()
    assert revised['experiment']['method_sha256'] == record['revised']['method']
    payload['method']['formalism'] = {'invented': 'not a scientific string'}
    with pytest.raises(ArtifactValidationError, match='MethodDesign formalism'):
        revise_linked_design(candidate=base['candidate'], method=base['method'],
            experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])


def test_linked_revision_projection_bounds_long_unchanged_fields():
    _, base, _ = materials()
    method = dict(base['method'])
    method['formalism'] = 'step ' * 20000
    projection = linked_revision_projection(
        candidate=base['candidate'],
        method=method,
        experiment=base['experiment'],
        issues=[{'issue_id': 'original-issue'}],
        strategy='revise_method',
    )
    assert projection['method']['formalism']['truncated'] is True
    assert projection['method']['formalism']['length'] == len(method['formalism'])
    assert len(json.dumps(projection)) < len(json.dumps(method))


def test_incomplete_optional_experiment_repair_does_not_duplicate_full_body():
    _, base, _ = materials()
    previous = {
        'hypothesis': deepcopy(base['candidate']),
        'method': deepcopy(base['method']),
        'experiment': {
            key: deepcopy(value) for key, value in base['experiment'].items()
            if key != 'subject_api'
        },
        'responses': [],
        'reason': 'repair the execution target fields',
    }
    previous['experiment']['execution_target'] = 'subject_api'
    inputs = dict(candidate=base['candidate'], method=base['method'],
                  experiment=base['experiment'], issues=[], strategy='revise_experiment')
    projected = linked_repair_inputs(inputs, previous)
    assert projected['candidate'] == inputs['candidate']
    assert projected['method'] == inputs['method']
    assert projected['experiment'] == base['experiment']
    compact = linked_repair_output_projection(projected, previous)
    assert compact['experiment']['status'] == 'incomplete_output'
    assert 'subject_api' in compact['experiment']['missing_fields']
    assert len(json.dumps(compact, ensure_ascii=False)) < len(json.dumps(previous, ensure_ascii=False))


@pytest.mark.parametrize('replacement', ['complete', 'null', 'incomplete'])
def test_linked_output_repair_preserves_candidate_sources_and_required_originals(replacement):
    from edara.agent.output_feedback import corrected_output_prompt
    _, base, payload = materials()
    payload['method'] = {k:deepcopy(base['method'][k]) for k in _METHOD_MODEL_FIELDS}
    payload['method']['formalism'] = 'Unvalidated complete algorithm ' + 'step ' * 1100
    if replacement == 'null':
        payload['method'] = None
    elif replacement == 'incomplete':
        del payload['method']['inputs']
    inputs = dict(candidate=base['candidate'], method=base['method'], experiment=base['experiment'],
                  issues=[{'issue_id':'original-issue', 'message':'Preserve the stated experimental limits.'}],
                  strategy='revise_method')
    prompt = dict(operation='revise_linked_design', inputs=inputs, resource_summary={'cpu':'verified'})
    before = deepcopy((prompt, payload))
    feedback = dict(field=None, feedback_id='feedback-a', errors={'response':'Fix a field type.'})
    result = corrected_output_prompt(json.dumps(prompt), feedback,
        {'research_intent':{'strategy':'revise_method'}}, 'proposer', previous=payload)
    head, tail = result.split('\n<output_correction>\n')
    shown = json.loads(head)
    correction = json.loads(tail.split('\n</output_correction>')[0])
    if replacement == 'incomplete':
        assert correction['previous_output']['method']['status'] == 'incomplete_output'
        assert 'inputs' in correction['previous_output']['method']['missing_fields']
    else:
        assert correction['previous_output'] == payload
    assert correction['errors'] == feedback['errors']
    assert shown['inputs']['issues'] == inputs['issues']
    assert shown['resource_summary'] == prompt['resource_summary']
    assert shown['inputs']['candidate']['original_sha256'] == canonical_sha256(base['candidate'])
    assert shown['inputs']['candidate']['binding']['evidence_view_sha256'] == base['candidate']['evidence_view_sha256']
    assert shown['inputs']['experiment'] == base['experiment']  # Null means unchanged, not absent.
    if replacement == 'complete':
        assert shown['inputs']['method']['scientific_body_from'] == 'output_correction.previous_output.method'
        assert result.count(payload['method']['formalism']) == 1
    else:
        assert shown['inputs']['method'] == base['method']
    assert (prompt, payload) == before


@pytest.mark.parametrize('fault', ['identity', 'wrong_issue', 'invalid_experiment', 'no_change'])
def test_invalid_whole_revision_cannot_create_partial_current_design(fault):
    workspace, base, payload = materials()
    before = deepcopy(workspace.values)
    if fault == 'identity':
        payload['hypothesis']['candidate_id'] = 'model-invented-identity'
    elif fault == 'wrong_issue':
        payload['responses'][0]['issue_id'] = 'new-unreviewed-issue'
    elif fault == 'invalid_experiment':
        payload['experiment'] = {k:deepcopy(base['experiment'][k]) for k in _EXPERIMENT_MODEL_FIELDS if k in base['experiment']}
        payload['experiment']['procedures'] = []
    else:
        payload['hypothesis'] = None
    with pytest.raises(ArtifactValidationError):
        revise_linked_design(candidate=base['candidate'], method=base['method'], experiment=base['experiment'],
                             payload=payload, issues=[{'issue_id':'original-issue'}])
    assert workspace.values == before
