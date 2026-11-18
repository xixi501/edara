"""Opt-in stage-rubrics/v10: deterministic preflight audit + ExperimentPlan confound gate."""
from copy import deepcopy

from .stage_rubrics import QUESTIONS as V2_QUESTIONS
from .stage_rubrics_v9 import (
    AUTHOR_GUIDANCE as PREVIOUS_AUTHOR,
    CORE_CRITERIA_BY_STAGE as PREVIOUS_CORE,
    QUESTIONS as PREVIOUS_QUESTIONS,
    SPEC as PREVIOUS_SPEC,
)

CORE_CRITERIA_BY_STAGE = {
    **PREVIOUS_CORE,
    'experiment_plan': (*PREVIOUS_CORE['experiment_plan'], 'att-02'),
}

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['idea']['dat-01'] += (
    ' 对 preflight_audit.unverified_entities 标出的外部命名实体：若确为未在准入材料中出现的文献、基准或方法，'
    '须删除、补充来源或明确标为待核验/待证明，避免无依据引述；检查 consistency_issues 与前瞻措辞。')
QUESTIONS['proposal']['dat-01'] += (
    ' 核对 preflight_audit 中的外部未入库实体与一致性告警，未在准入材料与上游绑定中建立的实体不得写成已验证参考。')
QUESTIONS['experiment_plan']['att-02'] = (
    V2_QUESTIONS['method']['att-02'] +
    ' 检查 preflight_audit.confound_gaps 与 alternative_explanations：exploratory/confirmatory 设计中每项替代解释'
    '须在 conditions、protocol 或 analysis/falsification 中有可区分的对照条件、观测或判定规则。')
QUESTIONS['experiment_plan']['ana-01'] += (
    ' 结合 preflight_audit.consistency_issues 与 unverified_entities 核查：hypothesis、decision_rules 与'
    ' analysis.interpretation_rules 的量化阈值及方向必须一致，外部名称须有准入材料依据或标注待核验。')
QUESTIONS['experiment_plan']['val-02'] += (
    ' 结合 preflight_audit 检查 falsification、decision_rules 与 stop_conditions，确认阴性与反证结果能够实际否定原假设，'
    '不得出现与支持判据同构的退化证伪条件。')

_PREFLIGHT_AUTHOR_SUFFIX = (
    ' Ensure named external methods, benchmarks or datasets outside the admitted packet are cited from'
    ' admitted evidence or explicitly marked unverified/to-verify rather than asserted as established.'
    ' Keep quantitative effect thresholds aligned between hypothesis/prediction and decision/falsification'
    ' rules, and resolve any reported preflight_diagnostics before resubmitting.'
)
AUTHOR_GUIDANCE = {
    kind: value + _PREFLIGHT_AUTHOR_SUFFIX + (
        ' Map each entry in alternative_explanations to at least one discriminating arm, protocol step,'
        ' metric, or falsification condition across conditions/protocol/analysis/decision_rules.'
        if kind == 'experiment_plan' else ''
    )
    for kind, value in PREVIOUS_AUTHOR.items()
}

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v10', version='v10')
SPEC['approval'] = {
    'decision': 'opt_in_preflight_and_confound_calibration',
    'date': '2026-11-19',
    'scope': 'Explicit adoption only; couples deterministic ReviewPacket preflight signals with core ExperimentPlan att-02 gate.',
}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['authoring_guidance'] = AUTHOR_GUIDANCE
SPEC['stage_policy']['core_criterion_ids'] = {stage: list(keys) for stage, keys in CORE_CRITERIA_BY_STAGE.items()}


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE[stage]}
    policy['core_criterion_ids'] = {stage: list(CORE_CRITERIA_BY_STAGE.get(stage, ()))}
    return value
