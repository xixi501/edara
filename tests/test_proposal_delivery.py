from copy import deepcopy

import pytest

from edara.agent import proposal_conditions as c, proposal_contracts as pc, proposal_delivery as d
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError
from edara.errors import ArtifactValidationError
from edara.agent.proposal_rubrics_data import SPEC
from test_proposal_conditions import bundle, comparison_fields


def selected_materials():
    anchor, view, choices = bundle()
    comparison = c.build_comparison(**comparison_fields(anchor, view, choices))
    original = choices['candidates'][1]
    fields = {k: deepcopy(v) for k, v in original.items() if k not in {'schema_version', 'candidate_id'}}
    fields.update(status='selected', revision=2, parent_candidate_id=original['candidate_id'], trigger_reason='hypothesis_selected')
    selected = c.build_candidate(**fields)
    method = pc.build_method_design(candidate_sha256=pc._digest(selected), evidence_view_sha256=pc._digest(view),
        evidence_ids=selected['evidence_ids'], mechanism=selected['mechanism'], intervention_location='Retrieval decision',
        baseline_difference='Compare paths instead of confidence thresholds', formalism='Disagreement controls retrieval',
        inputs=['Question and retrieval paths'], outputs=['Answer and coverage'], excluded_complexity=['Model training'])
    return anchor, view, choices, comparison, selected, method


def plan_for(selected, method, view):
    fields = {key: 'An explicit prospective design choice' for key in d.TEXT_FIELDS}
    fields.update({key: ['One fixed prospective design element'] for key in d.LIST_FIELDS})
    fields['condition_tests'] = [dict(use_id='use-main', test='Hold data fixed and change shift strength',
        supports='Lower unsupported answer rate at matched coverage', falsifies='Higher unsupported answer rate',
        inconclusive='Overlapping uncertainty intervals')]
    return d.build_plan(**fields, candidate_sha256=pc._digest(selected), method_sha256=pc._digest(method),
                        evidence_view_sha256=pc._digest(view))


def test_research_plan_binds_selected_conditions_without_subject_api():
    anchor, view, choices, comparison, selected, method = selected_materials()
    plan = plan_for(selected, method, view)
    assert d.bind_plan(plan, candidate=selected, method=method, evidence_view=view) == plan
    assert pc.validate_experiment_plan(plan) == plan
    assert plan['experiment_status'] == 'not_run'
    assert 'execution_target' not in plan and 'subject_api' not in plan
    objects = {pc._digest(x): x for x in (anchor, choices, comparison)}
    assert d.read_selection(objects.__getitem__, pc._digest(comparison), candidate=selected,
        evidence_view=view, rubrics=SPEC) == comparison


@pytest.mark.parametrize('defect', ['missing_condition', 'wrong_method', 'execution_claim', 'changed_candidate'])
def test_delivery_rejects_inconsistent_or_executed_material(defect):
    anchor, view, choices, comparison, selected, method = selected_materials()
    plan = plan_for(selected, method, view)
    if defect == 'missing_condition': plan['condition_tests'][0]['use_id'] = 'unknown-use'
    if defect == 'wrong_method': plan['method_sha256'] = 'f' * 64
    if defect == 'execution_claim': plan['experiment_status'] = 'completed'
    plan['plan_id'] = pc._derived('research-proposal-plan', {k: v for k, v in plan.items() if k != 'plan_id'})
    with pytest.raises((ArtifactValidationError, StateStoreError)):
        if defect == 'changed_candidate':
            selected['material_uses'][0]['adaptation'] = 'A new mechanism inserted after selection'
            objects = {pc._digest(x): x for x in (anchor, choices, comparison)}
            d.read_selection(objects.__getitem__, pc._digest(comparison), candidate=selected, evidence_view=view, rubrics=SPEC)
        else:
            d.bind_plan(plan, candidate=selected, method=method, evidence_view=view)


def test_research_delivery_does_not_complete_execution_target():
    from edara.agent.native_proposal_state import completion_status
    refs = {key: ObjectRef('run-a', 'research_artifact', 'edara.test/v1', 'a' * 64, 1).as_dict() for key in d.MATERIALS}
    value = dict(schema_version=d.COMPLETION, source_state_ref=StateRef('run-a', 2, 'b' * 64).as_dict(),
        material_refs=refs, verdict='research_proposal_reviewed', review_status='open_issues', experiment_status='not_run')
    assert completion_status(value, 'proposal-prefix') == 'completed'
    with pytest.raises(StateStoreError, match='execution task'):
        completion_status(value, 'exploratory-experiment')


def test_unreviewed_task_has_no_research_delivery():
    class NoTask:
        def get(self, *args): return None
    with pytest.raises(StateStoreError, match='frozen task'):
        d.derive_completion(NoTask())
