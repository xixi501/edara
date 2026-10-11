from copy import deepcopy

import pytest

from edara.errors import ArtifactValidationError
from edara.agent import proposal_conditions as c
from edara.agent import proposal_contracts as pc
from edara.agent.proposal_evidence_v5 import build
from edara.agent.proposal_rubrics_data import SPEC
from test_proposal_rubrics import conditional_sources
from test_agent_proposal_contracts import _candidate


def bundle():
    base, read = conditional_sources()
    view = build(base, read)
    row = view['evidence'][0]
    anchor = c.build_anchor(research_scope_sha256='a' * 64,
        evidence_view_sha256=pc._digest(view), research_question='How to handle distribution shift?',
        constraints=['One development case'], non_goals=['No scientific execution'],
        success_conditions=['Deliver a falsifiable research proposal'], uncertainties=['Transfer is unproven'],
        gap=dict(limitation='Confidence may lose calibration under shift', evidence_ids=[row['evidence_id']],
                 target_improvement='Use retrieval reliably', unknown_boundaries=['Shift strength']),
        delivery=dict(kind='research_proposal', requirements=['Method and experiment plan with review']))
    candidates = []
    for index, mechanism in enumerate(('Calibrate confidence before selective retrieval.',
                                        'Use disagreement between independent retrieval paths.')):
        fields = _candidate(view, status='draft', evidence_ids=[row['evidence_id']], mechanism=mechanism)
        fields = {k: v for k, v in fields.items() if k not in {'candidate_id', 'schema_version'}}
        fields['intervention'] = ('Estimate calibration on shifted examples.' if index == 0 else
                                  'Compare document paths without a confidence threshold.')
        fields['observable_prediction'] = ('Calibrated selective retrieval improves coverage.' if index == 0 else
                                          'Path diversity reduces unsupported answers.')
        use = dict(use_id='use-main', atom_id=row['target_atom_id'], evidence_ids=[row['evidence_id']],
            purpose='Adapt the source mechanism', source_condition=row['source_context']['atom']['technical_atom']['condition'],
            target_context='A shifted distribution', adaptation=mechanism, claim=fields['observable_prediction'],
            condition_status='unknown', justification='Transfer has not been measured',
            verification='Compare error and coverage before and after shift')
        candidates.append(c.build_candidate(**fields, anchor_sha256=pc._digest(anchor), material_uses=[use]))
    choice = c.build_set(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(view),
                        candidates=candidates, selected_candidate_id=None)
    return anchor, view, choice


def comparison_fields(anchor, view, choices, status='unknown'):
    assessments = []
    for candidate in choices['candidates']:
        use = candidate['material_uses'][0]
        assessments.append(dict(candidate_id=candidate['candidate_id'], candidate_sha256=pc._digest(candidate),
            checks=[dict(use_id=use['use_id'], status=status, evidence_ids=use['evidence_ids'],
                justification='Inspect the claimed transfer against its source conditions',
                verification='Measure calibration after a controlled shift', resolution='none', resolution_basis=None)],
            criteria=[dict(criterion_id=key, rationale='Assess the specified mechanism in this scope') for key in c.CRITERIA]))
    return dict(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(view),
        hypothesis_set_sha256=pc._digest(choices), rubrics_sha256=pc._digest(SPEC), revision_round=choices['revision_round'],
        assessments=assessments, outcome='selected', selected_candidate_id=choices['candidates'][1]['candidate_id'],
        rationale='The second mechanism avoids assuming calibration under shift', revision_instructions=[],
        revision_target_candidate_id=None)


@pytest.mark.parametrize('status', ['supported', 'unknown'])
def test_second_candidate_can_be_selected_with_current_sources(status):
    anchor, view, choices = bundle()
    comparison = c.build_comparison(**comparison_fields(anchor, view, choices, status))
    assert c.bind_comparison(comparison, candidates=choices, anchor=anchor,
                             evidence_view=view, rubrics=SPEC)['selected_candidate_id'] == choices['candidates'][1]['candidate_id']
    assert pc.validate_hypothesis_set(choices) == choices


def test_selection_rejects_unresolved_conflict():
    anchor, view, choices = bundle()
    with pytest.raises(ArtifactValidationError, match='unresolved contradicted'):
        c.build_comparison(**comparison_fields(anchor, view, choices, 'contradicted'))


@pytest.mark.parametrize('defect', ['unknown_id', 'stale_set', 'stale_candidate', 'missing_check', 'fake_resolution'])
def test_comparison_cannot_replace_its_sources(defect):
    anchor, view, choices = bundle()
    fields = comparison_fields(anchor, view, choices)
    if defect == 'unknown_id': fields['selected_candidate_id'] = 'hypothesis-unknown'
    if defect == 'stale_set': fields['hypothesis_set_sha256'] = 'd' * 64
    if defect == 'stale_candidate': fields['assessments'][0]['candidate_sha256'] = 'd' * 64
    if defect == 'missing_check': fields['assessments'][0]['checks'][0]['use_id'] = 'omitted-use'
    if defect == 'fake_resolution':
        fields['assessments'][1]['checks'][0].update(status='contradicted', resolution='scope_restricted',
            resolution_basis=dict(field='claim', quote='A change only invented by the comparator'))
    with pytest.raises(ArtifactValidationError):
        c.bind_comparison(c.build_comparison(**fields), candidates=choices,
                          anchor=anchor, evidence_view=view, rubrics=SPEC)


@pytest.mark.parametrize('defect', ['condition', 'foreign_evidence', 'stale_anchor'])
def test_material_uses_cannot_smuggle_sources(defect):
    anchor, view, choices = bundle()
    fields = {k: deepcopy(v) for k, v in choices['candidates'][0].items() if k not in {'candidate_id', 'schema_version'}}
    if defect == 'condition': fields['material_uses'][0]['source_condition'] = 'Unrestricted use'
    if defect == 'foreign_evidence':
        fields['evidence_ids'].append('evidence-rejected')
        fields['material_uses'][0]['evidence_ids'] = ['evidence-rejected']
    if defect == 'stale_anchor': fields['anchor_sha256'] = 'e' * 64
    with pytest.raises(ArtifactValidationError):
        candidates = [c.build_candidate(**fields), choices['candidates'][1]]
        updated = c.build_set(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(view),
                              candidates=candidates, selected_candidate_id=None)
        c.validate_sources(anchor=anchor, candidates=updated, evidence_view=view)


def test_only_one_targeted_revision_preserves_the_rival():
    anchor, view, choices = bundle()
    fields = comparison_fields(anchor, view, choices, 'contradicted')
    old = choices['candidates'][0]
    fields.update(outcome='revise', selected_candidate_id=None, revision_instructions=['Restrict the shifted-domain claim'],
                  revision_target_candidate_id=old['candidate_id'])
    comparison = c.build_comparison(**fields)
    revised_fields = {k: deepcopy(v) for k, v in old.items() if k not in {'candidate_id', 'schema_version'}}
    revised_fields.update(revision=2, parent_candidate_id=old['candidate_id'], status='revised', scope='Mild shift only')
    revised = c.build_candidate(**revised_fields)
    updated = c.build_set(anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(view),
        candidates=[revised, choices['candidates'][1]], selected_candidate_id=None,
        revision_round=1, parent_set_sha256=pc._digest(choices))
    assert c.bind_revision(updated, previous=choices, comparison=comparison) == updated
    retry = comparison_fields(anchor, view, updated)
    retry.update(outcome='revise', selected_candidate_id=None, revision_target_candidate_id=revised['candidate_id'],
                 revision_instructions=['Try again'])
    with pytest.raises(ArtifactValidationError, match='exhausted'):
        c.build_comparison(**retry)
