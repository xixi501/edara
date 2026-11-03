"""Explicit stage-boundary calibration; the v2 specification remains immutable."""
from copy import deepcopy

from .stage_rubrics import SPEC as V2_SPEC, QUESTIONS as V2_QUESTIONS


QUESTIONS = deepcopy(V2_QUESTIONS)
QUESTIONS['idea']['att-01'] = (
    '为什么这一思路可能回答问题？原理、前提、关键接口和未经证明的桥接假设是否相容，'
    '是否说明检查路径？此时不要求最终实现参数、完整评分公式或实验结果。')
QUESTIONS['method']['dat-02'] = (
    '被评对象、生成者和评价者分别可见什么，参考答案或标签按什么独立依据和程序形成，'
    '如何避免泄漏与循环自证？检查当前可定义的信息边界与参考质量；实际下载的划分校验和、'
    '已采集标签及环境回执不是本阶段的必备材料，缺失参考形成定义仍是当前缺口。')
QUESTIONS['method']['res-01'] = (
    '候选数据、任务、评分及关键比较资源是否有可核验的身份、存在和获取依据？'
    '新采集或自建材料须有明确的采集/构建定义与可行性依据，不要求未来数据已经存在。'
    '仅有资源名称、角色、截止日期或以后核验的承诺不充分；实际下载、安装、授权取得与计算分配回执留给 Preparation。')
QUESTIONS['proposal']['prb-01'] = (
    '是否忠实整合绑定的 Idea、Method 和当前正式授权的 RQ/范围？前瞻覆盖指设计能够回答问题，'
    '不要求已经取得结果。保留范围变更前未回答的问题；不能用改措辞把未定义的比较或测量写成已覆盖。')
QUESTIONS['experiment_plan']['res-01'] = (
    '资源版本或有依据的确定性选择规则、任务/评分材料定义及获取条件是否具体可核验？'
    '拟采集或构建材料须冻结相应协议与可行性依据。实际取得、安装、许可落实和环境检查由 Preparation '
    '通过回执证明；其缺失本身不等于设计不合格，但科学定义不清或关键资源没有可行获取依据仍阻断设计。')

EXAMPLES = {
    'idea': [
        '机制、前提与可检验方向清楚且有适当检查路径，可在最终参数未定时达到 Idea 职责；'
        '关键组合原理相互冲突或只是列出方法名称，则仍有当前缺口。',
    ],
    'method': [
        '已识别公开资源的版本/可核验出处、任务与标注定义和获取条件，尚未实际下载：'
        '按当前设计与获取依据判断，下载校验和可列为后续义务。',
        '只写以后选一个数据集、量表或比较基线，并给负责人和截止日期：'
        '若仍不能判断对象、测量或获取可行性，不能据此通过。',
        '研究本来需要新采集的数据：检查总体、采集/标注程序、资源与获取可行性，'
        '实际招募、许可签署和数据采集留到相应阶段；不能要求未来观测已经发生。',
        '资源已经可下载但任务测量了另一种能力，或代理指标没有适用依据：'
        'mea-01 仍应指出当前测量缺口，不由 res-01 的充分性抵消。',
    ],
    'proposal': [
        '设计可回答绑定的问题但尚无实验结果，与设计中没有对应比较/测量是两种不同情形；'
        '前者保留前瞻措辞，后者定位责任节点并保留阻断意见。',
    ],
    'experiment_plan': [
        '任务、资源选择、评分、独立单位和分析规则已可执行核查，但尚未安装环境或取得最终许可：'
        '保留具体 Preparation 义务，不把安装/许可回执缺失单独当作科学设计拒绝。',
        '把关键指标、比较对象或资源存在依据全部写成未来再定义：'
        '即使安排了检查人和截止日期，当前 Plan 仍可能不充分。',
    ],
}

SPEC = deepcopy(V2_SPEC)
SPEC.update(schema_version='edara.stage-rubrics/v3', version='v3')
SPEC['approval'] = {'decision':'approved_stage_boundary_calibration', 'date':'2026-11-03',
    'scope':'Clarify prospective design versus acquisition duties; preserve independent Review and current scientific blockers.'}
SPEC['stage_policy']['acceptance_questions'] = QUESTIONS
SPEC['stage_policy']['calibration_examples'] = EXAMPLES


def projection(stage):
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']:item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    value['stage_policy']['acceptance_questions'] = {stage:deepcopy(QUESTIONS[stage])}
    value['stage_policy']['calibration_examples'] = {stage:deepcopy(EXAMPLES.get(stage, []))}
    return value
