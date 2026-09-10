from copy import deepcopy

import pytest

from edara.agent.exploration_design import revise_linked_design, validate_linked_revision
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
    payload['experiment'] = {k:deepcopy(base['experiment'][k]) for k in _EXPERIMENT_MODEL_FIELDS}
    payload['experiment']['claim'] = 'A local synthetic mechanism diagnostic with limited interpretation.'
    record, revised = revise_linked_design(candidate=base['candidate'], method=base['method'],
        experiment=base['experiment'], payload=payload, issues=[{'issue_id':'original-issue'}])
    assert set(record['changes']) == {'hypothesis','method','experiment'}
    assert revised['method']['inputs'] == payload['method']['inputs']
    assert revised['experiment']['claim'] == payload['experiment']['claim']


@pytest.mark.parametrize('fault', ['identity', 'wrong_issue', 'invalid_experiment', 'no_change'])
def test_invalid_whole_revision_cannot_create_partial_current_design(fault):
    workspace, base, payload = materials()
    before = deepcopy(workspace.values)
    if fault == 'identity':
        payload['hypothesis']['candidate_id'] = 'model-invented-identity'
    elif fault == 'wrong_issue':
        payload['responses'][0]['issue_id'] = 'new-unreviewed-issue'
    elif fault == 'invalid_experiment':
        payload['experiment'] = {k:deepcopy(base['experiment'][k]) for k in _EXPERIMENT_MODEL_FIELDS}
        payload['experiment']['procedures'] = []
    else:
        payload['hypothesis'] = None
    with pytest.raises(ArtifactValidationError):
        revise_linked_design(candidate=base['candidate'], method=base['method'], experiment=base['experiment'],
                             payload=payload, issues=[{'issue_id':'original-issue'}])
    assert workspace.values == before
