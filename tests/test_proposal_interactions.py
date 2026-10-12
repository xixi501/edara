"""Composition checks affect selection and prospective tests, not scientific truth."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.errors import ArtifactValidationError
from edara.agent import proposal_conditions as c, proposal_contracts as pc, proposal_delivery as d
from edara.agent import condition_aware_proposal as profile
from edara.agent.store_v2 import ObjectRef
from edara.agent.proposal_rubrics_data import SPEC
from test_proposal_conditions import bundle, comparison_fields
from test_proposal_delivery import selected_materials, plan_for


def composition_bundle(*, two_uses=True):
    anchor, view, old = bundle()
    candidates = []
    for candidate in old['candidates']:
        fields = {k: deepcopy(v) for k, v in candidate.items() if k not in {'schema_version', 'candidate_id'}}
        if two_uses:
            extra = deepcopy(fields['material_uses'][0])
            extra.update(use_id='use-sharing', purpose='Share retrieval information', adaptation='Share cached documents')
            fields['material_uses'].append(extra)
        candidates.append(c.build_candidate(schema_version=c.CANDIDATE_V3, interactions=[], **fields))
    choices = c.build_set(schema_version=c.SET_V3, anchor_sha256=pc._digest(anchor),
        evidence_view_sha256=pc._digest(view), candidates=candidates, selected_candidate_id=None)
    return anchor, view, choices


def composition_comparison_fields(anchor, view, choices):
    fields = comparison_fields(anchor, view, choices)
    for candidate, assessment in zip(choices['candidates'], fields['assessments']):
        check = assessment['checks'][0]
        assessment['checks'] = [dict(deepcopy(check), use_id=u['use_id']) for u in candidate['material_uses']]
        uses = {u['use_id']: u for u in candidate['material_uses']}
        assessment['interaction_checks'] = [dict(from_use_id=a, to_use_id=b, status='unknown',
            affected_condition=uses[b]['source_condition'], evidence_ids=sorted(set(uses[a]['evidence_ids'] + uses[b]['evidence_ids'])),
            justification='Shared information may change the independence premise',
            verification='Compare covariance with and without shared information', resolution='none', resolution_basis=None)
            for a, b in sorted(c.ordered_pairs(candidate['material_uses']))]
    return fields


def bind(fields, anchor, view, choices, **kwargs):
    record = c.build_comparison(schema_version=c.COMPARISON_V2, **fields)
    return c.bind_comparison(record, candidates=choices, anchor=anchor, evidence_view=view, rubrics=SPEC, **kwargs)


@pytest.mark.parametrize('two_uses', [False, True])
def test_independent_comparison_checks_author_omissions_and_selects_second(two_uses):
    anchor, view, choices = composition_bundle(two_uses=two_uses)
    comparison = bind(composition_comparison_fields(anchor, view, choices), anchor, view, choices)
    assert comparison['selected_candidate_id'] == choices['candidates'][1]['candidate_id']
    assert all(not candidate['interactions'] for candidate in choices['candidates'])
    assert len(comparison['assessments'][1]['interaction_checks']) == (2 if two_uses else 0)
    assert pc.validate_hypothesis_set(choices) == choices


@pytest.mark.parametrize('defect', ['missing_direction', 'repeat', 'external_use', 'rewritten_condition',
    'foreign_evidence', 'unresolved_conflict', 'unknown_without_test', 'invented_resolution'])
def test_pair_gate_rejects_incomplete_or_unbound_decisions(defect):
    anchor, view, choices = composition_bundle()
    fields = composition_comparison_fields(anchor, view, choices)
    checks = fields['assessments'][1]['interaction_checks']
    if defect == 'missing_direction': checks.pop()
    if defect == 'repeat': checks.append(deepcopy(checks[0]))
    if defect == 'external_use': checks[0]['from_use_id'] = 'use-outside'
    if defect == 'rewritten_condition': checks[0]['affected_condition'] = 'All circumstances'
    if defect == 'foreign_evidence': checks[0]['evidence_ids'] = ['evidence-outside']
    if defect == 'unresolved_conflict': checks[0]['status'] = 'contradicted'
    if defect == 'unknown_without_test': checks[0]['verification'] = ''
    if defect == 'invented_resolution':
        checks[0].update(status='contradicted', resolution='scope_restricted',
            resolution_basis=dict(use_id=checks[0]['to_use_id'], field='target_context', quote='Invented restriction'))
    with pytest.raises(ArtifactValidationError):
        bind(fields, anchor, view, choices)


def test_no_interaction_does_not_cancel_single_use_conflict():
    anchor, view, choices = composition_bundle()
    fields = composition_comparison_fields(anchor, view, choices)
    for row in fields['assessments'][1]['interaction_checks']:
        row.update(status='no_interaction', affected_condition=None, verification='')
    fields['assessments'][1]['checks'][0]['status'] = 'contradicted'
    with pytest.raises(ArtifactValidationError, match='unresolved contradicted mechanism'):
        bind(fields, anchor, view, choices)


def revised_bundle(change):
    anchor, view, choices = composition_bundle(two_uses=False)
    fields = composition_comparison_fields(anchor, view, choices)
    fields.update(outcome='revise', selected_candidate_id=None, revision_instructions=['Restrict the claim'],
                  revision_target_candidate_id=choices['candidates'][1]['candidate_id'])
    fields['assessments'][1]['checks'][0]['status'] = 'contradicted'
    comparison = bind(fields, anchor, view, choices)
    original = choices['candidates'][1]
    revised_fields = {k: deepcopy(v) for k, v in original.items() if k not in {'schema_version', 'candidate_id'}}
    revised_fields.update(status='revised', revision=2, parent_candidate_id=original['candidate_id'])
    change(revised_fields)
    revised = c.build_candidate(schema_version=c.CANDIDATE_V3, **revised_fields)
    updated = c.build_set(schema_version=c.SET_V3, anchor_sha256=pc._digest(anchor), evidence_view_sha256=pc._digest(view),
        candidates=[choices['candidates'][0], revised], selected_candidate_id=None, revision_round=1,
        parent_set_sha256=pc._digest(choices))
    return anchor, view, choices, comparison, updated


@pytest.mark.parametrize('change', [
    lambda f: f['material_uses'][0].update(condition_status='supported'),
    lambda f: f['material_uses'][0].update(use_id='renamed-only'),
    lambda f: f['material_uses'][0].update(justification='A more persuasive explanation'),
    lambda f: f.update(mechanism=f['mechanism'].replace(' ', '  ')),
])
def test_revision_rejects_labels_rename_explanation_and_whitespace_only(change):
    _, _, previous, comparison, updated = revised_bundle(change)
    with pytest.raises(ArtifactValidationError, match='must change mechanism'):
        c.bind_revision(updated, previous=previous, comparison=comparison)


def test_recomparison_binds_actual_parent_and_changed_resolution_field():
    anchor, view, previous, prior, updated = revised_bundle(
        lambda f: f['material_uses'][0].update(use_id='renamed-use', target_context='Mild shift only'))
    c.bind_revision(updated, previous=previous, comparison=prior)
    fields = composition_comparison_fields(anchor, view, updated)
    fields['previous_comparison_sha256'] = pc._digest(prior)
    check = fields['assessments'][1]['checks'][0]
    check.update(status='contradicted', resolution='scope_restricted',
        resolution_basis=dict(use_id='renamed-use', field='target_context', quote='Mild shift only'))
    with pytest.raises(ArtifactValidationError):
        bind(fields, anchor, view, updated)
    assert bind(fields, anchor, view, updated, previous_candidates=previous, previous_comparison=prior)
    use = updated['candidates'][1]['material_uses'][0]
    check['resolution_basis'] = dict(use_id=use['use_id'], field='claim', quote=use['claim'])
    with pytest.raises(ArtifactValidationError, match='changed corresponding endpoint'):
        bind(fields, anchor, view, updated, previous_candidates=previous, previous_comparison=prior)


@pytest.mark.parametrize('status', ['supported', 'unknown'])
def test_revision_cannot_erase_prior_conflict_with_status_and_unrelated_mechanism_edit(status):
    anchor, view, previous, prior, updated = revised_bundle(lambda f: f.update(mechanism=f['mechanism'] + ' Add a control.'))
    fields = composition_comparison_fields(anchor, view, updated)
    fields['previous_comparison_sha256'] = pc._digest(prior)
    fields['assessments'][1]['checks'][0]['status'] = status
    with pytest.raises(ArtifactValidationError, match='status label'):
        bind(fields, anchor, view, updated, previous_candidates=previous, previous_comparison=prior)


def test_unchanged_rival_cannot_erase_its_prior_conflict():
    anchor, view, previous, prior, updated = revised_bundle(lambda f: f['material_uses'][0].update(target_context='Mild shift'))
    prior_fields = {k: deepcopy(v) for k, v in prior.items() if k not in {'schema_version', 'comparison_id'}}
    prior_fields['assessments'][0]['checks'][0]['status'] = 'contradicted'
    prior = c.build_comparison(schema_version=c.COMPARISON_V2, **prior_fields)
    fields = composition_comparison_fields(anchor, view, updated)
    fields.update(previous_comparison_sha256=pc._digest(prior), selected_candidate_id=updated['candidates'][0]['candidate_id'])
    fields['assessments'][0]['checks'][0]['status'] = 'supported'
    fields['assessments'][1]['checks'][0]['status'] = 'contradicted'
    with pytest.raises(ArtifactValidationError, match='status label'):
        bind(fields, anchor, view, updated, previous_candidates=previous, previous_comparison=prior)


def test_retained_pair_conflict_cannot_turn_into_no_interaction():
    anchor, view, previous = composition_bundle()
    fields = composition_comparison_fields(anchor, view, previous)
    fields.update(outcome='revise', selected_candidate_id=None, revision_instructions=['Resolve sharing'],
                  revision_target_candidate_id=previous['candidates'][1]['candidate_id'])
    fields['assessments'][1]['interaction_checks'][0]['status'] = 'contradicted'
    prior = bind(fields, anchor, view, previous)
    old = previous['candidates'][1]
    changed = {k: deepcopy(v) for k, v in old.items() if k not in {'schema_version', 'candidate_id'}}
    changed.update(parent_candidate_id=old['candidate_id'], status='revised', revision=2,
                   mechanism=old['mechanism'] + ' Add a control.')
    candidate = c.build_candidate(schema_version=c.CANDIDATE_V3, **changed)
    updated = c.build_set(schema_version=c.SET_V3, anchor_sha256=c.pc._digest(anchor), evidence_view_sha256=c.pc._digest(view),
        candidates=[previous['candidates'][0], candidate], selected_candidate_id=None, revision_round=1,
        parent_set_sha256=c.pc._digest(previous))
    fields = composition_comparison_fields(anchor, view, updated)
    fields['previous_comparison_sha256'] = c.pc._digest(prior)
    fields['assessments'][1]['interaction_checks'][0].update(status='no_interaction', affected_condition=None, verification='')
    with pytest.raises(ArtifactValidationError, match='no_interaction'):
        bind(fields, anchor, view, updated, previous_candidates=previous, previous_comparison=prior)


def test_composition_plan_uses_actual_comparison_including_unreported_pairs():
    anchor, view, choices = composition_bundle()
    comparison = bind(composition_comparison_fields(anchor, view, choices), anchor, view, choices)
    original = choices['candidates'][1]
    fields = {k: deepcopy(v) for k, v in original.items() if k not in {'schema_version', 'candidate_id'}}
    fields.update(status='selected', revision=2, parent_candidate_id=original['candidate_id'])
    candidate = c.build_candidate(schema_version=c.CANDIDATE_V3, **fields)
    old_method = selected_materials()[-1]
    method = pc.build_method_design(**{k: (pc._digest(candidate) if k == 'candidate_sha256' else v)
        for k, v in old_method.items() if k not in {'schema_version', 'method_id'}})
    old_plan = plan_for(candidate, method, view)
    fields = {k: deepcopy(v) for k, v in old_plan.items() if k not in {'schema_version', 'plan_id', 'experiment_status'}}
    base = fields['condition_tests'][0]
    fields['condition_tests'] = [dict(base, use_id=u['use_id']) for u in candidate['material_uses']]
    fields['interaction_tests'] = [dict(from_use_id=a, to_use_id=b, **{k: v for k, v in base.items() if k != 'use_id'})
        for a, b in sorted(c.ordered_pairs(candidate['material_uses']))]
    plan = d.build_plan(schema_version=d.PLAN_V2, comparison_sha256=pc._digest(comparison), **fields)
    assert d.bind_plan(plan, candidate=candidate, method=method, evidence_view=view, comparison=comparison) == plan
    assert pc.validate_experiment_plan(plan) == plan
    for defect in ('omitted_pair', 'stale_comparison'):
        changed = deepcopy(fields)
        if defect == 'omitted_pair': changed['interaction_tests'].pop()
        bad = d.build_plan(schema_version=d.PLAN_V2, comparison_sha256=(pc._digest(comparison)
            if defect == 'omitted_pair' else 'f' * 64), **changed)
        with pytest.raises(ArtifactValidationError):
            d.bind_plan(bad, candidate=candidate, method=method, evidence_view=view, comparison=comparison)


def test_composition_requires_explicit_profile_and_old_defaults_stay_old():
    config = dict(schema_version=profile.CONFIG_V2, delivery='research_proposal', requirements=['Reviewed proposal'])
    ref = ObjectRef('run', 'config_capsule', 'edara.config-capsule/v1', 'a' * 64, 1)
    view = SimpleNamespace(get=lambda *args: dict(config_capsule=ref.as_dict()),
        read_blob=lambda _: json.dumps(dict(condition_aware_proposal=config)).encode())
    assert profile.composition_enabled(view)
    config['schema_version'] = profile.CONFIG
    assert not profile.composition_enabled(view)
    assert not profile.composition_enabled(SimpleNamespace())
    assert bundle()[2]['schema_version'] == c.SET
    assert plan_for(*selected_materials()[-2:], selected_materials()[1])['schema_version'] == d.PLAN
