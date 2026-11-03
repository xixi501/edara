"""Explicit completion deadlines for prospective artifacts and future duties."""
from copy import deepcopy

from .stage_rubrics_v4 import SPEC as PREVIOUS_SPEC, QUESTIONS as PREVIOUS_QUESTIONS

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['proposal']['prb-01'] += (
    '本阶段审核绑定设计的忠实整合，不以尚未创作下一阶段 Plan 或其最终字段作为阻断；'
    '当前机制、比较、测量或范围的缺陷仍须指出，不能转交未来阶段而放行。')

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v5', version='v5')
SPEC['approval'] = {'decision': 'approved_stage_deadline_clarification', 'date': '2026-11-03',
    'scope': 'Keep scientific gates while assigning future artifact obligations to their completion stage.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['artifact_completion_transitions'] = {
    'idea': 'idea_to_method', 'method': 'method_to_proposal',
    'proposal': 'proposal_to_plan_design', 'experiment_plan': 'plan_to_execution'}


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    value['stage_policy']['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    value['stage_policy']['calibration_examples'] = {
        stage: deepcopy(SPEC['stage_policy']['calibration_examples'].get(stage, []))}
    return value
