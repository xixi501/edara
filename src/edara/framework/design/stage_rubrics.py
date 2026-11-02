"""Normative stage-rubrics/v2: fifteen criteria, explicit stage acceptance duties.

The historical fourteen-item specification stays frozen in rubrics_data. This is
the adopted stage policy, not the unrelated twenty-item rubrics_v2 experiment.
"""
from copy import deepcopy

from .rubrics_data import SPEC as ORIGINAL


QUESTIONS = {
    'idea': {
        'prb-01': '研究对象、问题、研究类型及有限主张是否清楚，并对应用户 RQ？此时不要求最终实验参数。',
        'prb-02': '相对现有证据，本研究能减少什么有价值的不确定性？复现和边界检验可以成立，不要求新颖性排名。',
        'att-01': '为什么这一思路可能回答问题？原理、前提和未经证明的假设是否清楚且相容？',
        'dat-01': '动机、支持和反对证据是否忠实于来源及其条件？是否明确区分事实、外推和未知？',
        'val-02': '哪些可观察结果会支持、反驳或要求修订该思路？此时可用定性方向，精确阈值留给 Plan。',
    },
    'method': {
        'bas-01': '核心比较或参考是什么，为什么足以检验贡献？合理候选的选择与排除是否有理由？',
        'bas-02': '信息、数据、计算与选择过程的公平性原则是否明确，无法控制的差异如何限定解释？',
        'att-01': '方法的机制、接口和适用条件是否相容？关键桥接假设及其检查路径是否明确？',
        'att-02': '设计能否区分影响主张的替代解释？因果、描述、复现各按其实际主张判断，不强加因果目标。',
        'dat-02': '被评对象、生成者和评价者分别能看到什么？参考答案或标签如何形成，如何避免泄漏与循环自证？',
        'mea-01': 'RQ→研究对象/任务总体→可观测量→指标→比较是否对应？候选任务和评分是否真的测量所声称的能力，代理和外推是否有依据？',
        'res-01': '候选数据、任务及评分材料是否有可核验的存在和获取依据？依赖与缺口是否明确？只有名称不充分，实际下载可留给 Preparation。',
        'val-01': '是否有独立于结果生产者的参考、复算或核验路径，能发现核心错误？',
    },
    'proposal': {
        'prb-01': '是否忠实整合绑定的 Idea、Method 和用户 RQ，保留研究对象与范围，未用改措辞静默缩小问题？',
        'prb-02': '贡献定位是否有已有证据支持，并清楚说明预期新增认识及边界？',
        'dat-01': '来源、假设和待获得结果是否被如实呈现，保留反证和未知，未把设计写成已观察事实？',
        'ana-02': '拟提出的主张是否在该设计可能支持的范围内，关键局限及未完成义务是否保留？不要求尚未执行的实验证据。',
    },
    'experiment_plan': {
        'bas-02': '各条件可见信息、计算/调用预算、数据用途及选择规则是否具体且可核对？',
        'dat-02': '数据划分、盲法、参考形成、评价隔离及泄漏检查是否落实为协议？',
        'mea-01': '任务定义、选择规则、评分公式和估计目标是否冻结且可计算，仍能回答绑定的 RQ？资源公开不等于测量有效。',
        'ana-01': '独立单位、抽样/精度依据、重复、聚合、缺失、多重比较和停止规则是否一致，足以支持目标分析？重复调用不能冒充独立样本。',
        'res-01': '资源版本或确定性选择规则、任务与评分材料、获取条件是否可核验？实际取得和环境检查由 Preparation 通过回执证明。',
        'res-02': '步骤、接口、参数、预算与失败处理是否足以执行和审计？未解决工程依赖是否有具体后续义务？Plan 通过不授予执行权限。',
        'val-01': '是否安排独立复算、检查及输入到结论的可追溯记录，并能核验主要比较？',
        'val-02': '是否预先定义支持、反驳、不确定、修订及停止的判别规则，避免看结果后改口径？',
    },
    'result_assessment': {
        'bas-02': '实际比较条件是否符合 Plan，偏差及其对公平性的影响是否完整披露？',
        'dat-02': '实际数据用途、参考质量及隔离是否有记录支持，泄漏和无效数据是否被识别？',
        'mea-01': '实际任务与计算指标是否仍对应冻结定义，偏差对研究对象和测量解释有何影响？',
        'ana-01': '实际单位、缺失、重复、聚合、多重比较、停止及分析是否符合预定规则，偏离是否可审计？',
        'ana-02': '每个结论是否有有效结果支持并保留不确定性？失败、无效数据和未知结果不能当成正向或阴性科学证据。',
        'val-01': '独立复算和关键结果核验是否完成且可追溯，执行事实与科学解释是否区分？',
        'val-02': '是否如实应用预定判别规则，包括阴性、不确定和修订；不能因结果不利事后更改研究类型？',
    },
    'study_synthesis': {
        'prb-01': '综合结论是否回答用户 RQ，并准确界定研究对象、研究类型和最终主张？',
        'prb-02': '相对已有认识实际新增什么信息，包括复现、阴性和边界结果？',
        'dat-01': '是否忠实整合所有相关实验、来源、反证、失败与局限，避免选择性报告？',
        'ana-02': '综合主张是否与全部有效证据相称，未跨实验或超出总体作无依据外推？',
        'val-01': '主要结论能否沿材料、协议、结果及独立核验记录追溯和复现？',
        'val-02': '是否依据预定规则说明研究结论、未决问题及后续修订条件，保留阴性和不确定结果？',
    },
}

# These broad old scores are replaced by assigned duties and the always-on
# constraints/RQ checks. Source checklists remain separately bound and mandatory.
MERGED_CRITERIA = {
    'grounding': ['dat-01', 'att-01'],
    'alignment': ['prb-01', 'mea-01', 'constraints', 'rq:*'],
    'consistency': ['att-01', 'ana-01', 'ana-02', 'constraints'],
    'falsifiability': ['val-02'],
    'identifiability': ['att-02', 'mea-01', 'val-01'],
    'fidelity': ['prb-01', 'dat-01'],
    'experimental_design': ['bas-02', 'dat-02', 'mea-01', 'ana-01', 'res-01', 'res-02', 'val-01', 'val-02'],
    'result_validity': ['dat-02', 'mea-01', 'ana-01', 'ana-02', 'val-01', 'val-02'],
    'claim_completeness': ['prb-01', 'dat-01', 'ana-02', 'val-01', 'val-02'],
}

SPEC = deepcopy(ORIGINAL)
SPEC.update(schema_version='edara.stage-rubrics/v2', version='v2')
SPEC['approval'] = {'decision': 'approved_stage_policy', 'date': '2026-11-02',
                    'scope': 'Stage duties only; scientific artifacts require independent Review.'}
next(source for source in SPEC['sources'] if source['id'] == 'edara')['paths'] = [
    'src/edara/framework/design/rubrics_data.py', 'docs/ARCHITECTURE.md']
SPEC['rating_policy'].update(
    additional={},
    blocking='每项分配到当前阶段的职责均须满足；当前缺口阻断 Gate，不能由其他高分抵消，不能标为未来或不适用。',
    stage_relative='按阶段验收问题解释等级。前瞻设计的充分性不等于实证效果成立；匹配实际研究类型和主张。')
SPEC['stage_policy'] = {
    'scope_guard': ORIGINAL['stage_policy']['scope_guard'],
    'invariants': [
        '用户 RQ、范围及显式约束跨阶段有效；改变研究对象或缩小范围需要正式决策，不以改表述规避。',
        '不得伪造观察或歪曲来源；约束检查包含该底线，即使本阶段未单列 dat-01。',
        '只评当前分配的条款；当前科学未知不能伪装为未来工程义务。',
        '未来义务保留责任版本、核验阶段与期限；Preparation 按确切 Plan 的工程回执检查，不重复整库评分。',
        '继承依赖的资格只对确切版本、材料和评审绑定有效；新发现的上游缺陷定位到最早责任版本并重新修订和评审。',
        'Reviewer 只见系统投影的当前材料，不见历史投票；历史意见保留给 Author 和 Policy。',
        '阶段子集在评审前冻结；Reviewer 不得因拒绝、结果方向或模型能力自行删减职责。',
    ],
    'acceptance_questions': QUESTIONS,
    'merged_criteria': MERGED_CRITERIA,
}
criteria = {item['criterion_id']: item for item in SPEC['criteria']}
criteria['bas-01']['title'] = '对照相关性'
criteria['bas-02']['title'] = '比较公平性'
criteria['att-01'].update(title='方法原理与假设相容性',
    requirement='方法原理、假设、接口与适用条件相容；组合、迁移和外推的未证实部分明确且有适当核验路径。',
    evidence='方法原理、来源条件、接口、假设及验证思路；没有组合的研究不要求人为组合原子。',
    anchors={
        'not_met': '方法前提或条件冲突，仍把无依据的推断或组合效果写成已证实事实。',
        'major_gap': '思路可能成立，但关键原理、假设、接口或条件变化未说明。',
        'stage_adequate': '原理和前提清楚且相容，未证实环节已标明，并按本阶段给出检查路径或限定主张。',
        'well_supported': '关键前提有依据或可核查设计支持，说明前提失效会影响哪些主张。'})
criteria['att-02'].update(title='归因与替代解释',
    requirement='根据实际主张区分关键替代解释；因果归因需要识别设计，描述、复现和流程检验采用相应验证。')
criteria['dat-02']['title'] = '信息边界与参考质量'
criteria['ana-01'].update(title='分析与统计设计',
    requirement='分析单位、抽样与精度依据、重复、聚合、缺失、多重比较及停止规则与主张一致；不设置统一最低样本量。')
criteria['ana-01']['anchors']['major_gap'] = '单位、抽样或精度理由、关键分析及停止规则未充分定义，或跨材料定义不一致。'
criteria['ana-01']['anchors']['stage_adequate'] = '本阶段所需单位、规模理由、重复、聚合、缺失、多重比较及停止规则明确、一致且可追溯。'
criteria['ana-02']['title'] = '主张与证据相称'
criteria['res-01'].update(title='资源可获得性与依赖',
    requirement='资源身份、版本或选择规则、存在及获取依据可核验；任务与评分材料的依赖和缺口明确。任务是否测量研究对象由 mea-01 单独判断。',
    anchors={
        'not_met': '虚构资源或评分材料的存在和可用性，或把尚未取得的资源写成已经取得。',
        'major_gap': '只有资源名称或愿望，缺少可核验的身份、存在、获取依据或关键依赖。',
        'stage_adequate': '本阶段所需资源身份、可核验存在和获取条件明确，工程获取与未知依赖有具体责任和期限。',
        'well_supported': '关键依赖已核对，替代方案及剩余获取风险有可审计依据。'})
criteria['res-02']['title'] = '执行协议与预算'
criteria['val-01']['title'] = '独立核验与复现'
criteria['val-02']['title'] = '判别结果与修订规则'
criteria['val-02']['evidence'] = '结果解释、修订、补证及停止条件，和保留的未决问题。'
SPEC['criteria'].append({
    'criterion_id': 'mea-01', 'dimension': '研究对象与测量',
    'title': '研究对象与测量有效性',
    'requirement': '研究问题、对象/任务总体、可观测量、指标和比较形成明确对应；代理测量和外推有依据，资源公开或易得不代表任务匹配。',
    'anchors': {
        'not_met': '任务或指标明显测量了另一对象，却声称回答原问题；只改表述掩盖不匹配。',
        'major_gap': '总体、任务选择、评分或估计目标不清，或缺少代理测量和外推依据。',
        'stage_adequate': '按阶段落实问题到任务及测量的对应关系，选择与计算定义适当，代理及外推边界明确。',
        'well_supported': '测量链有独立依据或核验，并检查合理替代任务/指标下解释是否稳定。'},
    'evidence': '绑定 RQ、总体与任务定义、选择依据、评分协议、估计目标和测量核验。',
    'sources': ['measurement', 'benchmark_lottery', 'edara'],
})
SPEC['sources'].extend([
    {'id': 'measurement', 'url': 'https://arxiv.org/abs/1912.05511',
     'use': '构念、操作化与测量之间的有效性检查。'},
    {'id': 'benchmark_lottery', 'url': 'https://arxiv.org/abs/2107.07002',
     'use': '任务和评测选择影响结论；公开可得不能替代适用性证据。'},
])


def projection(stage):
    """Send only assigned criteria/anchors/questions, with the full library hash elsewhere."""
    value = deepcopy(SPEC)
    assigned = QUESTIONS[stage]
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in assigned]
    value['stage_policy']['acceptance_questions'] = {stage: deepcopy(assigned)}
    return value
