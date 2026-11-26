"""Unified declarative stage-rubrics/v10 specification + Substance-before-Style criteria.

Consolidates stage-rubrics/v2..v10 into one declarative module (replacing the
9 chained deepcopy delta files) while preserving the frozen v1 specification in
rubrics_data.py for legacy replay.
"""
from __future__ import annotations

from copy import deepcopy

from .rubrics_data import SPEC as ORIGINAL

CORE_CRITERIA_BY_STAGE = {
    'idea': ('prb-01', 'att-01', 'dat-01'),
    'method': ('bas-01', 'att-01', 'mea-01'),
    'proposal': ('prb-01', 'dat-01'),
    'experiment_plan': ('mea-01', 'ana-01', 'val-02', 'dat-02', 'att-02'),
}

QUESTIONS = {
    'idea': {
        'prb-01': '研究对象、问题、研究类型及有限主张是否清楚，并对应用户 RQ？此时不要求最终实验参数。',
        'prb-02': (
            '相对现有证据，本研究能减少什么有价值的不确定性？复现和边界检验可以成立，不要求新颖性排名。'
            ' 若非 core 问题仍属合理的前瞻性范围或后期细化义务，可在 `rubric.applicability="future"` (`level="pending"`) '
            '中记录清晰的后续 `required_by` 责任，而不是阻断当前 Idea。'
        ),
        'att-01': (
            '为什么这一思路可能回答问题？原理、前提、关键接口和未经证明的桥接假设是否相容，'
            '是否说明检查路径？此时不要求最终实现参数、完整评分公式或实验结果。'
            ' 在 Idea 阶段只判断机制、前提和未证明的假设是否清楚且相容，以及提出的比较能否区分该主张；'
            '不要求给出 parameter/FLOP-matched 的具体对照、最终实验参数或实现级消融细节，这些属于 Method/Plan 阶段。'
        ),
        'dat-01': (
            '动机、支持和反对证据是否忠实于来源及其条件？是否明确区分事实、外推和未知？'
            '反证的对象、任务、实现和条件必须与来源一致；局部失败不自动否定所有相关方法，'
            '不同来源不能合并成同一实验。区分复现既有方法与受其启发的新机制。'
            '比较来源与当前方案的任务、对象、条件和结论范围。迁移依据不足时注明争议及其影响，'
            '不能自动推成当前方法必然无效，也不能以局限说明免除错误引用。'
            ' 来源条件或反证的遗漏，只有当前 claim 依赖该条件时才构成当前缺陷；'
            '不影响 claim 的可选细节应作为 limitation/advisory 记录，不应单独据此判 ineligible。'
            ' 对 preflight_audit.unverified_entities 标出的外部命名实体：若确为未在准入材料中出现的文献、基准或方法，'
            '须删除、补充来源或明确标为待核验/待证明，避免无依据引述；检查 consistency_issues 与前瞻措辞。'
        ),
        'val-02': (
            '哪些可观察结果会支持、反驳或要求修订该思路？此时可用定性方向，精确阈值留给 Plan。'
            ' 若证伪阈值或定量判据的精细校准属于 Method/Proposal/Plan 阶段细化而非当前机制缺口，可通过 '
            '`applicability="future"` (`level="pending"`) 带入后续阶段。'
        ),
    },
    'method': {
        'bas-01': (
            '核心比较或参考是什么，为什么足以检验贡献？合理候选的选择与排除是否有理由？'
            '对照必须能区分核心机制的作用；不把重复描述同一操作当作独立对照。'
            '只要求能检验本主张的比较，不强制增加额外任务或固定数量的消融。'
        ),
        'bas-02': '信息、数据、计算与选择过程的公平性原则是否明确，无法控制的差异如何限定解释？',
        'att-01': '方法的机制、接口和适用条件是否相容？关键桥接假设及其检查路径是否明确？',
        'att-02': '设计能否区分影响主张的替代解释？因果、描述、复现各按其实际主张判断，不强加因果目标。',
        'dat-02': (
            '被评对象、生成者和评价者分别可见什么，参考答案或标签按什么独立依据和程序形成，'
            '如何避免泄漏与循环自证？检查当前可定义的信息边界与参考质量；实际下载的划分校验和、'
            '已采集标签及环境回执不是本阶段的必备材料，缺失参考形成定义仍是当前缺口。'
        ),
        'mea-01': (
            'RQ→研究对象/任务总体→可观测量→指标→比较是否对应？候选任务和评分是否真的测量所声称的能力，代理和外推是否有依据？'
            '用最简单反例检查目标是否退化：常数决策、极端参数或移除核心机制后仍能轻易达到同一目标吗？'
            '若是，指出定义或对照为何不能识别主张；这是设计推演，不要求先运行实验。'
        ),
        'res-01': (
            '候选数据、任务、评分及关键比较资源是否有可核验的身份、存在和获取依据？'
            '新采集或自建材料须有明确的采集/构建定义与可行性依据，不要求未来数据已经存在。'
            '仅有资源名称、角色、截止日期或以后核验的承诺不充分；实际下载、安装、授权取得与计算分配回执留给 Preparation。'
            '资源阻断意见须在现有理由中指出缺少哪项信息、缺少它如何影响当前科学判断，'
            '以及最迟应在哪个阶段核验。已有依据的确定性选择或采集规则可以充分；'
            '只有名称、截止日期或未来再决定的承诺不能代替该依据。'
            '选择规则不证明满足规则的资源确实存在；核对可满足依据或有根据的采集/构建路线。'
            '额外设备、场所、数据集或数量要求须说明对当前科学判断的必要性。'
        ),
        'val-01': '是否有独立于结果生产者的参考、复算或核验路径，能发现核心错误？',
    },
    'proposal': {
        'prb-01': (
            '是否忠实整合绑定的 Idea、Method 和当前正式授权的 RQ/范围？前瞻覆盖指设计能够回答问题，'
            '不要求已经取得结果。保留范围变更前未回答的问题；不能用改措辞把未定义的比较或测量写成已覆盖。'
            '整合时不得额外承诺未由绑定 Idea、Method 或正式范围支持的研究结论；'
            '必要对照、测量条件与未解决问题不能因简化表达而被删去。'
            '本阶段审核绑定设计的忠实整合，不以尚未创作下一阶段 Plan 或其最终字段作为阻断；'
            '当前机制、比较、测量或范围的缺陷仍须指出，不能转交未来阶段而放行。'
            '若绑定 Method 本身不能回答 RQ，应明确返回上游修订；'
            'Proposal 只能纠正自身对上游的误述，不能偷偷换掉上游科学定义。'
            '对照系统提供的精确上游定义和当前稿件；区分忠实展开、新增承诺及定义冲突。'
            '字段差异只是定位线索；是否构成科学冲突由独立判断决定，作者声称已修复不是证据。'
        ),
        'prb-02': '贡献定位是否有已有证据支持，并清楚说明预期新增认识及边界？',
        'dat-01': (
            '来源、假设和待获得结果是否被如实呈现，保留反证和未知，未把设计写成已观察事实？'
            '科学正文只描述当前方案、证据和未知；历史评审通过、已修复声明不是科学证据。'
            '不得把计划、估算或未执行的模拟写成已经观察到的结果。'
            ' 核对 preflight_audit 中的外部未入库实体与一致性告警，未在准入材料与上游绑定中建立的实体不得写成已验证参考。'
        ),
        'ana-02': '拟提出的主张是否在该设计可能支持的范围内，关键局限及未完成义务是否保留？不要求尚未执行的实验证据。',
    },
    'experiment_plan': {
        'bas-02': '各条件可见信息、计算/调用预算、数据用途及选择规则是否具体且可核对？',
        'dat-02': '数据划分、盲法、参考形成、评价隔离及泄漏检查是否落实为协议？',
        'mea-01': '任务定义、选择规则、评分公式和估计目标是否冻结且可计算，仍能回答绑定的 RQ？资源公开不等于测量有效。',
        'ana-01': (
            '独立单位、抽样/精度依据、重复、聚合、缺失、多重比较和停止规则是否一致，足以支持目标分析？重复调用不能冒充独立样本。'
            '区分规划假设、可复算的解析估算、待执行模拟与有回执的计算结果。'
            '声称已执行计算须有可核验输入、方法和输出；精确数值或作者自述不是回执。'
            '检查效应量、样本单位、单/双侧错误率、临界值、区间、多重比较及停止/分流规则是否一致；'
            '结果知情的精度或样本量调整不能伪装成预先冻结的设计。'
            ' 结合 preflight_audit.consistency_issues 与 unverified_entities 核查：hypothesis、decision_rules 与'
            ' analysis.interpretation_rules 的量化阈值及方向必须一致，外部名称须有准入材料依据或标注待核验。'
        ),
        'res-01': (
            '资源版本或有依据的确定性选择规则、任务/评分材料定义及获取条件是否具体可核验？'
            '拟采集或构建材料须冻结相应协议与可行性依据。实际取得、安装、许可落实和环境检查由 Preparation '
            '通过回执证明；其缺失本身不等于设计不合格，但科学定义不清或关键资源没有可行获取依据仍阻断设计。'
            '资源阻断意见须在现有理由中指出缺少哪项信息、缺少它如何影响当前科学判断，'
            '以及最迟应在哪个阶段核验。已有依据的确定性选择或采集规则可以充分；'
            '只有名称、截止日期或未来再决定的承诺不能代替该依据。'
            '选择规则不证明满足规则的资源确实存在；核对可满足依据或有根据的采集/构建路线。'
            '额外设备、场所、数据集或数量要求须说明对当前科学判断的必要性。'
        ),
        'res-02': '步骤、接口、参数、预算与失败处理是否足以执行和审计？未解决工程依赖是否有具体后续义务？Plan 通过不授予执行权限。',
        'val-01': '是否安排独立复算、检查及输入到结论的可追溯记录，并能核验主要比较？',
        'val-02': (
            '是否预先定义支持、反驳、不确定、修订及停止的判别规则，避免看结果后改口径？'
            '支持、反驳、无效性和不确定的判据应与正式分析一致；'
            '非显著结果或非正点估计本身不等于机制被证伪，负结果也不等于无法执行。'
            ' 结合 preflight_audit 检查 falsification、decision_rules 与 stop_conditions，确认阴性与反证结果能够实际否定原假设，'
            '不得出现与支持判据同构的退化证伪条件。'
        ),
        'att-02': (
            '设计能否区分影响主张的替代解释？因果、描述、复现各按其实际主张判断，不强加因果目标。'
            ' 检查 preflight_audit.confound_gaps 与 alternative_explanations：exploratory/confirmatory 设计中每项替代解释'
            '须在 conditions、protocol 或 analysis/falsification 中有可区分的对照条件、观测或判定规则。'
        ),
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

SUBSTANTIVE_CRITERIA_BY_STAGE = {
    stage: frozenset(CORE_CRITERIA_BY_STAGE.get(stage, ())) | frozenset({'constraints', 'grounding', 'alignment'})
    for stage in QUESTIONS
}


def substantive_blocking_criteria(stage: str) -> frozenset[str]:
    """Return Substance-before-Style mandatory criteria for a stage."""
    return SUBSTANTIVE_CRITERIA_BY_STAGE.get(stage, frozenset({'constraints', 'grounding', 'alignment'}))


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
CALIBRATION = (
    ' Distinguish a current logical/evidence/definition defect, a testable scientific hypothesis '
    'whose outcome remains unknown, and an optional enhancement. State the affected claim, earliest '
    'responsible stage and useful next action in existing fields. A clear prospective assumption '
    'with a discriminating test need not already be proved. Disclosure cannot excuse false citations '
    'or inconsistent definitions. Optional enhancements are not mandatory contributions.'
)
_PREFLIGHT_AUTHOR_SUFFIX = (
    ' Ensure named external methods, benchmarks or datasets outside the admitted packet are cited from'
    ' admitted evidence or explicitly marked unverified/to-verify rather than asserted as established.'
    ' Keep quantitative effect thresholds aligned between hypothesis/prediction and decision/falsification'
    ' rules, and resolve any reported preflight_diagnostics before resubmitting.'
)
AUTHOR_GUIDANCE = {
    'idea': (
        AUTHOR_COMMON + CALIBRATION
        + ' At the Idea stage, make the mechanism, premises and unproven assumptions compatible and state a '
        'comparison that can discriminate the claim. Do not manufacture parameter/FLOP-matched controls or '
        'final experimental parameters; those are Method/Plan duties.'
        + ' Core Idea duties (prb-01, att-01, dat-01) remain current gates; non-core scope or quantitative '
        'refinements should be framed honestly so downstream Method/Proposal work can resolve carried obligations.'
        + _PREFLIGHT_AUTHOR_SUFFIX
    ),
    'method': (
        AUTHOR_COMMON
        + ' Justify added resource counts, populations and implementation commitments against the '
        'scientific claim. Do not turn optional extensions into user requirements.'
        + CALIBRATION
        + ' Reason through constant decisions, extreme parameter values and removal of the core mechanism. '
        'Explain whether the objective and controls still distinguish the intended claim; do not invent '
        'experimental outcomes or require a fixed suite of ablations.'
        + _PREFLIGHT_AUTHOR_SUFFIX
    ),
    'proposal': (
        AUTHOR_COMMON
        + ' Compare the proposed synthesis with the exact bound upstream definitions. Correct your '
        'own misstatement without changing a correct Method; if the Method itself conflicts with '
        'the question, identify the upstream repair instead of silently redesigning it here. '
        'Preserve necessary controls and unresolved duties without adding unsupported commitments.'
        + CALIBRATION
        + ' Use design_comparison to locate the exact bound definitions. Distinguish faithful elaboration '
        'from a proposed new commitment or conflicting definition. Return a definition conflict to its '
        'upstream owner; do not hide it in integration prose or claim that review has already accepted it.'
        + _PREFLIGHT_AUTHOR_SUFFIX
    ),
    'experiment_plan': (
        AUTHOR_COMMON
        + ' Reconcile the estimand, independent unit, assumed effect, sample-size rationale, '
        'error rate and sidedness, confidence intervals, multiplicity, stopping and interpretation '
        'rules. Distinguish support, refutation, futility and inconclusive outcomes; non-significance '
        'alone is not falsification. Preserve the bound scope and label any proposed changes '
        'instead of inventing evidence to justify them. Keep the short hypothesis faithful to '
        'the mechanism and main prediction, with detailed analysis in the authoritative fields.'
        + CALIBRATION
        + _PREFLIGHT_AUTHOR_SUFFIX
        + ' Map each entry in alternative_explanations to at least one discriminating arm, protocol step,'
        ' metric, or falsification condition across conditions/protocol/analysis/decision_rules.'
    ),
}

EXAMPLES = {
    'idea': [
        '机制、前提与可检验方向清楚且有适当检查路径，可在最终参数未定时达到 Idea 职责；'
        '关键组合原理相互冲突或只是列出方法名称，则仍有当前缺口。',
        {'case': 'counterevidence_transfer',
         'scenario': 'A source reports failure on one object under one condition; the proposal studies another condition.',
         'interpretation': 'Check the transfer assumptions. Preserve unresolved relevance without inventing either universal refutation or proof of success.'},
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
        {'case': 'constant_objective',
         'scenario': 'A constant decision optimizes the proposed score regardless of the claimed mechanism.',
         'interpretation': 'Current measurement/control defect if the score cannot discriminate the claim; repair its definition, not merely its caveat.'},
        {'case': 'unknown_effect',
         'scenario': 'A bounded hypothesis has a defined contrast and informative positive, negative and uncertain outcomes.',
         'interpretation': 'The future effect is unknown; this alone is not a current design defect or a demand for preliminary experiments.'},
    ],
    'proposal': [
        '设计可回答绑定的问题但尚无实验结果，与设计中没有对应比较/测量是两种不同情形；'
        '前者保留前瞻措辞，后者定位责任节点并保留阻断意见。',
        {'case': 'upstream_definition_conflict',
         'scenario': 'The bound Method measures one quantity, while Proposal promises a different quantity under the same label.',
         'interpretation': 'Locate the conflicting definition. Correct a synthesis misstatement locally; change an invalid bound Method through its owner and new Review.'},
    ],
    'experiment_plan': [
        '任务、资源选择、评分、独立单位和分析规则已可执行核查，但尚未安装环境或取得最终许可：'
        '保留具体 Preparation 义务，不把安装/许可回执缺失单独当作科学设计拒绝。',
        '把关键指标、比较对象或资源存在依据全部写成未来再定义：'
        '即使安排了检查人和截止日期，当前 Plan 仍可能不充分。',
    ],
}


def _build_spec() -> dict:
    spec = deepcopy(ORIGINAL)
    spec.update(schema_version='edara.stage-rubrics/v10', version='v10')
    spec['approval'] = {
        'decision': 'opt_in_preflight_and_confound_calibration',
        'date': '2026-11-19',
        'scope': 'Explicit adoption only; couples deterministic ReviewPacket preflight signals with core ExperimentPlan att-02 gate.',
    }
    next(s for s in spec['sources'] if s['id'] == 'edara')['paths'] = [
        'src/edara/framework/design/rubrics_data.py', 'docs/ARCHITECTURE.md']
    spec['sources'].extend([
        {'id': 'measurement', 'url': 'https://arxiv.org/abs/1912.05511',
         'use': '构念、操作化与测量之间的有效性检查。'},
        {'id': 'benchmark_lottery', 'url': 'https://arxiv.org/abs/2107.07002',
         'use': '任务和评测选择影响结论；公开可得不能替代适用性证据。'},
    ])
    spec['rating_policy'].update(
        additional={},
        blocking='每项分配到当前阶段的职责均须满足；当前缺口阻断 Gate，不能由其他高分抵消，不能标为未来或不适用。',
        stage_relative='按阶段验收问题解释等级。前瞻设计的充分性不等于实证效果成立；匹配实际研究类型和主张。',
    )
    spec['stage_policy'] = {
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
        'calibration_examples': EXAMPLES,
        'artifact_completion_transitions': {
            'idea': 'idea_to_method', 'method': 'method_to_proposal',
            'proposal': 'proposal_to_plan_design', 'experiment_plan': 'plan_to_execution',
        },
        'authoring_guidance': AUTHOR_GUIDANCE,
        'core_criterion_ids': {stage: list(keys) for stage, keys in CORE_CRITERIA_BY_STAGE.items()},
    }
    by_id = {item['criterion_id']: item for item in spec['criteria']}
    by_id['bas-01']['title'] = '对照相关性'
    by_id['bas-02']['title'] = '比较公平性'
    by_id['att-01'].update(
        title='方法原理与假设相容性',
        requirement='方法原理、假设、接口与适用条件相容；组合、迁移和外推的未证实部分明确且有适当核验路径。',
        evidence='方法原理、来源条件、接口、假设及验证思路；没有组合的研究不要求人为组合原子。',
        anchors={
            'not_met': '方法前提或条件冲突，仍把无依据的推断或组合效果写成已证实事实。',
            'major_gap': '思路可能成立，但关键原理、假设、接口或条件变化未说明。',
            'stage_adequate': '原理和前提清楚且相容，未证实环节已标明，并按本阶段给出检查路径或限定主张。',
            'well_supported': '关键前提有依据或可核查设计支持，说明前提失效会影响哪些主张。',
        },
    )
    by_id['att-02'].update(
        title='归因与替代解释',
        requirement='根据实际主张区分关键替代解释；因果归因需要识别设计，描述、复现和流程检验采用相应验证。',
    )
    by_id['dat-02']['title'] = '信息边界与参考质量'
    by_id['ana-01'].update(
        title='分析与统计设计',
        requirement='分析单位、抽样与精度依据、重复、聚合、缺失、多重比较及停止规则与主张一致；不设置统一最低样本量。',
    )
    by_id['ana-01']['anchors']['major_gap'] = '单位、抽样或精度理由、关键分析及停止规则未充分定义，或跨材料定义不一致。'
    by_id['ana-01']['anchors']['stage_adequate'] = '本阶段所需单位、规模理由、重复、聚合、缺失、多重比较及停止规则明确、一致且可追溯。'
    by_id['ana-02']['title'] = '主张与证据相称'
    by_id['res-01'].update(
        title='资源可获得性与依赖',
        requirement='资源身份、版本或选择规则、存在及获取依据可核验；任务与评分材料的依赖和缺口明确。任务是否测量研究对象由 mea-01 单独判断。',
        anchors={
            'not_met': '虚构资源或评分材料的存在和可用性，或把尚未取得的资源写成已经取得。',
            'major_gap': '只有资源名称或愿望，缺少可核验的身份、存在、获取依据或关键依赖。',
            'stage_adequate': '本阶段所需资源身份、可核验存在和获取条件明确，工程获取与未知依赖有具体责任和期限。',
            'well_supported': '关键依赖已核对，替代方案及剩余获取风险有可审计依据。',
        },
    )
    by_id['res-02']['title'] = '执行协议与预算'
    by_id['val-01']['title'] = '独立核验与复现'
    by_id['val-02']['title'] = '判别结果与修订规则'
    by_id['val-02']['evidence'] = '结果解释、修订、补证及停止条件，和保留的未决问题。'
    spec['criteria'].append({
        'criterion_id': 'mea-01',
        'dimension': '研究对象与测量',
        'title': '研究对象与测量有效性',
        'requirement': '研究问题、对象/任务总体、可观测量、指标和比较形成明确对应；代理测量和外推有依据，资源公开或易得不代表任务匹配。',
        'anchors': {
            'not_met': '任务或指标明显测量了另一对象，却声称回答原问题；只改表述掩盖不匹配。',
            'major_gap': '总体、任务选择、评分或估计目标不清，或缺少代理测量和外推依据。',
            'stage_adequate': '按阶段落实问题到任务及测量的对应关系，选择与计算定义适当，代理及外推边界明确。',
            'well_supported': '测量链有独立依据或核验，并检查合理替代任务/指标下解释是否稳定。',
        },
        'evidence': '绑定 RQ、总体与任务定义、选择依据、评分协议、估计目标和测量核验。',
        'sources': ['measurement', 'benchmark_lottery', 'edara'],
    })
    return spec


SPEC = _build_spec()


def projection(stage: str) -> dict:
    """Project assigned criteria, anchors, questions, guidance and core gates for one stage."""
    value = deepcopy(SPEC)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in QUESTIONS[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(QUESTIONS[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: AUTHOR_GUIDANCE.get(stage, CALIBRATION)}
    policy['core_criterion_ids'] = {stage: list(CORE_CRITERIA_BY_STAGE.get(stage, ()))}
    return value
