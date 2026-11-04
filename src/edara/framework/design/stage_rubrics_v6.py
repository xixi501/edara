"""Candidate guidance for scientific provenance and internally consistent designs.

Explicit adoption is required. Engineering fixtures do not establish that a real
Reviewer follows these instructions; v1-v5 remain immutable historical contracts.
"""
from copy import deepcopy

from .stage_rubrics_v5 import SPEC as PREVIOUS_SPEC, QUESTIONS as PREVIOUS_QUESTIONS


QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['idea']['dat-01'] += (
    '反证的对象、任务、实现和条件必须与来源一致；局部失败不自动否定所有相关方法，'
    '不同来源不能合并成同一实验。区分复现既有方法与受其启发的新机制。')
QUESTIONS['proposal']['prb-01'] += (
    '若绑定 Method 本身不能回答 RQ，应明确返回上游修订；'
    'Proposal 只能纠正自身对上游的误述，不能偷偷换掉上游科学定义。')
QUESTIONS['proposal']['dat-01'] += (
    '科学正文只描述当前方案、证据和未知；历史评审通过、已修复声明不是科学证据。'
    '不得把计划、估算或未执行的模拟写成已经观察到的结果。')
QUESTIONS['experiment_plan']['ana-01'] += (
    '区分规划假设、可复算的解析估算、待执行模拟与有回执的计算结果。'
    '声称已执行计算须有可核验输入、方法和输出；精确数值或作者自述不是回执。'
    '检查效应量、样本单位、单/双侧错误率、临界值、区间、多重比较及停止/分流规则是否一致；'
    '结果知情的精度或样本量调整不能伪装成预先冻结的设计。')
QUESTIONS['experiment_plan']['val-02'] += (
    '支持、反驳、无效性和不确定的判据应与正式分析一致；'
    '非显著结果或非正点估计本身不等于机制被证伪，负结果也不等于无法执行。')
for stage in ('method', 'experiment_plan'):
    QUESTIONS[stage]['res-01'] += (
        '选择规则不证明满足规则的资源确实存在；核对可满足依据或有根据的采集/构建路线。'
        '额外设备、场所、数据集或数量要求须说明对当前科学判断的必要性。')

AUTHOR_COMMON = (
    ' Separate supplied observations, source-specific findings, modeling assumptions, analytic '
    'estimates and planned computations. A statement that a simulation or experiment was performed '
    'needs supplied verifiable inputs, methods and output evidence; do not invent a receipt or a '
    'numerical result. If computation is not authorized, give a labeled assumption, reproducible '
    'derivation or a future verification procedure, not a claim of execution. State the final '
    'scientific definitions in the artifact; keep prior reviewer votes, rubric repair narratives '
    'and claims that an objection was resolved out of scientific prose. Preserve source conditions '
    'and distinguish a newly specified method from faithful replication of an existing method.'
)
AUTHOR_GUIDANCE = {
    'idea': AUTHOR_COMMON,
    'method': AUTHOR_COMMON + (
        ' Justify added resource counts, populations and implementation commitments against the '
        'scientific claim. Do not turn optional extensions into user requirements.'),
    'proposal': AUTHOR_COMMON + (
        ' Compare the proposed synthesis with the exact bound upstream definitions. Correct your '
        'own misstatement without changing a correct Method; if the Method itself conflicts with '
        'the question, identify the upstream repair instead of silently redesigning it here. '
        'Preserve necessary controls and unresolved duties without adding unsupported commitments.'),
    'experiment_plan': AUTHOR_COMMON + (
        ' Reconcile the estimand, independent unit, assumed effect, sample-size rationale, '
        'error rate and sidedness, confidence intervals, multiplicity, stopping and interpretation '
        'rules. Distinguish support, refutation, futility and inconclusive outcomes; non-significance '
        'alone is not falsification. Preserve the bound scope and label any proposed changes '
        'instead of inventing evidence to justify them. Keep the short hypothesis faithful to '
        'the mechanism and main prediction, with detailed analysis in the authoritative fields.'),
}

SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v6', version='v6')
SPEC['approval'] = {
    'decision': 'approved_candidate_integrity_guidance', 'date': '2026-11-04',
    'scope': 'Explicit candidate; offline contract checks do not establish model judgment quality.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['authoring_guidance'] = AUTHOR_GUIDANCE


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE.get(stage, AUTHOR_COMMON)}
    return value
