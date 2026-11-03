"""Resource-objection explanations using the existing assigned stage duties."""
from copy import deepcopy

from .stage_rubrics_v3 import SPEC as PREVIOUS_SPEC, QUESTIONS as PREVIOUS_QUESTIONS

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
for stage in ('method', 'experiment_plan'):
    QUESTIONS[stage]['res-01'] += (
        '资源阻断意见须在现有理由中指出缺少哪项信息、缺少它如何影响当前科学判断，'
        '以及最迟应在哪个阶段核验。已有依据的确定性选择或采集规则可以充分；'
        '只有名称、截止日期或未来再决定的承诺不能代替该依据。')
QUESTIONS['proposal']['prb-01'] += (
    '整合时不得额外承诺未由绑定 Idea、Method 或正式范围支持的研究结论；'
    '必要对照、测量条件与未解决问题不能因简化表达而被删去。')

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v4', version='v4')
SPEC['approval'] = {'decision': 'approved_resource_reason_calibration', 'date': '2026-11-03',
    'scope': 'Explain current resource objections and preserve bound scope, scientific blockers and future duties.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    value['stage_policy']['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    value['stage_policy']['calibration_examples'] = {
        stage: deepcopy(SPEC['stage_policy']['calibration_examples'].get(stage, []))}
    return value
