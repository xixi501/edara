"""Idea-stage scope calibration: no Method-level matched-control demand."""
from copy import deepcopy

from .stage_rubrics_v7 import SPEC as PREVIOUS_SPEC, QUESTIONS as PREVIOUS_QUESTIONS, AUTHOR_GUIDANCE as PREVIOUS_AUTHOR, CALIBRATION

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['idea']['att-01'] += (
    ' 在 Idea 阶段只判断机制、前提和未证明的假设是否清楚且相容，以及提出的比较能否区分该主张；'
    '不要求给出 parameter/FLOP-matched 的具体对照、最终实验参数或实现级消融细节，这些属于 Method/Plan 阶段。')
QUESTIONS['idea']['dat-01'] += (
    ' 来源条件或反证的遗漏，只有当前 claim 依赖该条件时才构成当前缺陷；'
    '不影响 claim 的可选细节应作为 limitation/advisory 记录，不应单独据此判 ineligible。')

AUTHOR_GUIDANCE = {kind: value for kind, value in PREVIOUS_AUTHOR.items()}
AUTHOR_GUIDANCE['idea'] += (
    ' At the Idea stage, make the mechanism, premises and unproven assumptions compatible and state a '
    'comparison that can discriminate the claim. Do not manufacture parameter/FLOP-matched controls or '
    'final experimental parameters; those are Method/Plan duties.')

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v8', version='v8')
SPEC['approval'] = {'decision': 'approved_idea_stage_scope_calibration', 'date': '2026-11-11',
    'scope': 'Explicit adoption only; calibration guides reviewers, it does not relax independent Review.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['authoring_guidance'] = AUTHOR_GUIDANCE


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE.get(stage, CALIBRATION)}
    return value
