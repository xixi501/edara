"""Opt-in stage calibration; judgments and acceptance remain independent."""
from copy import deepcopy

from .stage_rubrics_v6 import SPEC as PREVIOUS_SPEC, QUESTIONS as PREVIOUS_QUESTIONS, AUTHOR_GUIDANCE as PREVIOUS_AUTHOR

QUESTIONS = deepcopy(PREVIOUS_QUESTIONS)
QUESTIONS['method']['mea-01'] += (
    '用最简单反例检查目标是否退化：常数决策、极端参数或移除核心机制后仍能轻易达到同一目标吗？'
    '若是，指出定义或对照为何不能识别主张；这是设计推演，不要求先运行实验。')
QUESTIONS['method']['bas-01'] += (
    '对照必须能区分核心机制的作用；不把重复描述同一操作当作独立对照。'
    '只要求能检验本主张的比较，不强制增加额外任务或固定数量的消融。')
QUESTIONS['idea']['dat-01'] += (
    '比较来源与当前方案的任务、对象、条件和结论范围。迁移依据不足时注明争议及其影响，'
    '不能自动推成当前方法必然无效，也不能以局限说明免除错误引用。')
QUESTIONS['proposal']['prb-01'] += (
    '对照系统提供的精确上游定义和当前稿件；区分忠实展开、新增承诺及定义冲突。'
    '字段差异只是定位线索；是否构成科学冲突由独立判断决定，作者声称已修复不是证据。')

CALIBRATION = (
    ' Distinguish a current logical/evidence/definition defect, a testable scientific hypothesis '
    'whose outcome remains unknown, and an optional enhancement. State the affected claim, earliest '
    'responsible stage and useful next action in existing fields. A clear prospective assumption '
    'with a discriminating test need not already be proved. Disclosure cannot excuse false citations '
    'or inconsistent definitions. Optional enhancements are not mandatory contributions.'
)
AUTHOR_GUIDANCE = {kind: value + CALIBRATION for kind, value in PREVIOUS_AUTHOR.items()}
AUTHOR_GUIDANCE['method'] += (
    ' Reason through constant decisions, extreme parameter values and removal of the core mechanism. '
    'Explain whether the objective and controls still distinguish the intended claim; do not invent '
    'experimental outcomes or require a fixed suite of ablations.')
AUTHOR_GUIDANCE['proposal'] += (
    ' Use design_comparison to locate the exact bound definitions. Distinguish faithful elaboration '
    'from a proposed new commitment or conflicting definition. Return a definition conflict to its '
    'upstream owner; do not hide it in integration prose or claim that review has already accepted it.')

EXAMPLES = {
    'method': [{'case':'constant_objective',
        'scenario':'A constant decision optimizes the proposed score regardless of the claimed mechanism.',
        'interpretation':'Current measurement/control defect if the score cannot discriminate the claim; repair its definition, not merely its caveat.'},
        {'case':'unknown_effect', 'scenario':'A bounded hypothesis has a defined contrast and informative positive, negative and uncertain outcomes.',
         'interpretation':'The future effect is unknown; this alone is not a current design defect or a demand for preliminary experiments.'}],
    'idea': [{'case':'counterevidence_transfer',
        'scenario':'A source reports failure on one object under one condition; the proposal studies another condition.',
        'interpretation':'Check the transfer assumptions. Preserve unresolved relevance without inventing either universal refutation or proof of success.'}],
    'proposal': [{'case':'upstream_definition_conflict',
        'scenario':'The bound Method measures one quantity, while Proposal promises a different quantity under the same label.',
        'interpretation':'Locate the conflicting definition. Correct a synthesis misstatement locally; change an invalid bound Method through its owner and new Review.'}],
}
SPEC = deepcopy(PREVIOUS_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v7', version='v7')
SPEC['approval'] = {'decision':'approved_candidate_responsibility_calibration', 'date':'2026-11-05',
    'scope':'Explicit adoption only; offline fixtures establish mechanism, not improved model judgment.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['authoring_guidance'] = AUTHOR_GUIDANCE
for stage, examples in EXAMPLES.items():
    SPEC['stage_policy']['calibration_examples'].setdefault(stage, []).extend(examples)


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE.get(stage, CALIBRATION)}
    return value
