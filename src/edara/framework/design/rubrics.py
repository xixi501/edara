"""Unified declarative stage-rubrics/v10 specification + Substance-before-Style criteria.

Consolidates stage-rubrics/v2..v10 into one declarative module (replacing the
9 chained deepcopy delta files) while preserving the frozen v1 specification
for legacy replay without runtime dependency on rubrics_data.py.
"""
from __future__ import annotations

from copy import deepcopy

V1_SPEC = {
    'schema_version': 'edara.proposal-rubrics/v1',
    'version': 'v1',
    'rating_policy': {
        'levels': ['not_met', 'major_gap', 'stage_adequate', 'well_supported'],
        'labels': ['明显不满足', '存在重要缺口', '满足当前阶段要求', '依据充分'],
        'additional': {
            'pending': '待证实：说明未知、责任阶段与解决方式。',
            'not_applicable': '不适用：说明与当前研究类型或阶段的关系。',
        },
        'no_total_score': True,
        'no_automatic_approval': True,
        'stage_relative': '依据充分指当前阶段的设计与依据充分，不意味着未运行的研究假设已经证实。',
        'blocking': '是否阻断依据当前阶段必须解决的具体问题及原生处置链，不由等级直接决定；表格完整不能解除问题。',
    },
    'stage_policy': {
        'hypothesis': '明确问题、价值、主张性质、主要依据与条件、候选对照和可检验方向；最终参数和实现可以待定。',
        'method': '说明比较、机制与条件相容性、资源候选、主要验证路径和范围；准备可确定的工程细节记录解决阶段。',
        'experiment': '正式实验前落实协议、分析单位、计数、方向、数据用途、参数、预算和停止条件；不能把影响主比较的选择留给执行。',
        'review': '按所评材料的阶段应用条款；保留全部未解决义务，不能由作者自评分或引用数量决定通过。',
        'scope_guard': '描述、复现、流程验证和科学推断采用匹配要求；不能在看到不利结果后仅改标签来变更研究性质。',
    },
    'sources': [
        {
            'id': 'researchagent',
            'url': 'https://arxiv.org/html/2404.07738v2',
            'use': '问题、方法、实验的阶段评审和案例校准；不照搬评分或宣称人类专家一致性。',
        },
        {
            'id': 'coscientist',
            'url': 'https://arxiv.org/html/2502.18864v1',
            'use': '前提检查、支持与反对证据、错误前提的重要性及修订。',
        },
        {
            'id': 'registered_reports',
            'url': 'https://www.cos.io/initiatives/registered-reports',
            'use': '区分设计阶段和结果阶段；不以正向结果作为必要条件。',
        },
        {
            'id': 'blade',
            'url': 'https://arxiv.org/html/2408.09667v1',
            'use': '允许有依据的多种科研决策，不用唯一文本答案判定修订。',
        },
        {
            'id': 'edara',
            'paths': [
                'plan222.md',
                'src/edara/stage1_atoms.py',
                'src/edara/agent/research_evidence_contracts.py',
                'src/edara/agent/scientific_definition.py',
            ],
            'use': '条件化技术原子、来源绑定 Evidence、原生科学问题与修订机制。',
        },
    ],
    'criteria': [
        {
            'criterion_id': 'prb-01',
            'dimension': '问题与贡献',
            'title': '问题与主张边界',
            'requirement': '明确研究对象、问题、主张范围及属于描述、复现、方法比较还是因果解释。',
            'anchors': {
                'not_met': '问题与目标无关，或把未获得的结果写成事实。',
                'major_gap': '问题可辨认，但对象、主张范围或研究类型不清，无法判断设计回答什么。',
                'stage_adequate': '对象与有限主张清楚，当前设计能对应问题，未知范围已说明。',
                'well_supported': '除满足要求外，还说明问题边界的依据及哪些邻近主张本研究不能回答。',
            },
            'evidence': '任务目标、假设范围、可观测预期及原有未解决问题。',
            'sources': ['researchagent', 'edara'],
        },
        {
            'criterion_id': 'prb-02',
            'dimension': '问题与贡献',
            'title': '预期知识增量',
            'requirement': '说明相对已有认识新增什么信息；创新不是所有研究有价值的必要条件。',
            'anchors': {
                'not_met': '无法说明任何可获得的认识，或用已知结果冒充新发现。',
                'major_gap': '只有新颖、有用等评价，缺少与已有工作或实际不确定性的联系。',
                'stage_adequate': '明确一个有价值的不确定性，说明复现、比较或边界检验能增加的认识。',
                'well_supported': '结合已知证据说明问题优先性，以及正向、阴性或不确定结果各自的信息价值。',
            },
            'evidence': '问题说明、最近相关工作、知识缺口及预期贡献边界。',
            'sources': ['researchagent', 'registered_reports'],
        },
        {
            'criterion_id': 'bas-01',
            'dimension': '基线与公平性',
            'title': '对照相关性与竞争力',
            'requirement': '对照能检验核心贡献；考虑任务匹配的合理强基线，排除时说明原因。',
            'anchors': {
                'not_met': '对照与核心问题无关，或仅用已知失效方法制造优势。',
                'major_gap': '对照能运行，但缺少会改变结论的合理候选或选择理由。',
                'stage_adequate': '包含与研究问题匹配的对照，候选选择和排除理由明确。',
                'well_supported': '比较已知合理候选，说明不同基线所检验的贡献及适用边界。',
            },
            'evidence': '基线说明、相关方法及选择理由；历史信息基线只在任务适用时要求。',
            'sources': ['researchagent', 'edara'],
        },
        {
            'criterion_id': 'bas-02',
            'dimension': '基线与公平性',
            'title': '比较条件可核对',
            'requirement': '明确并控制或解释信息、历史、数据、调用、计算和选择过程的差异。',
            'anchors': {
                'not_met': '把额外信息、泄漏或额外资源导致的差异直接归为所提方法的贡献。',
                'major_gap': '声称公平，但缺少关键资源、可见信息或选择流程的定义。',
                'stage_adequate': '关键比较条件明确，差异被控制或结论范围准确反映差异。',
                'well_supported': '能逐项核对资源与信息，并有合理比较识别不能完全控制的差异影响。',
            },
            'evidence': '信息边界、条件分配、预算、数据用途及比较定义。',
            'sources': ['edara', 'blade'],
        },
        {
            'criterion_id': 'att-01',
            'dimension': '归因与可辨识性',
            'title': '原子组合桥接',
            'requirement': '检查技术原子的接口、机制与条件是否相容；组合效果未经证实则明确为假设或外推。',
            'anchors': {
                'not_met': '条件相互冲突，仍把分别有依据的组件写成已证实的组合效果。',
                'major_gap': '组合可能成立，但关键接口或条件变化未说明，也未安排检查。',
                'stage_adequate': '保留各原子的条件，指出组合缺口，并提出适当的桥接检查或限定主张。',
                'well_supported': '关键相容性有来源或可核查设计支持，并说明失败会影响哪些组合主张。',
            },
            'evidence': '原子条件、组合位置、接口及验证思路；不强制无组合任务人为组合原子。',
            'sources': ['coscientist', 'edara'],
        },
        {
            'criterion_id': 'att-02',
            'dimension': '归因与可辨识性',
            'title': '设计对应研究主张',
            'requirement': '因果或机制主张需要区分合理替代解释；描述和复现采用匹配验证。',
            'anchors': {
                'not_met': '观测无法区分所声称的解释，却作确定性归因。',
                'major_gap': '存在直接影响结论的替代解释，设计未区分也未限制主张。',
                'stage_adequate': '比较或验证足以支撑当前限定主张；因果解释有适当区分设计。',
                'well_supported': '说明主要替代解释与可区分观测，并据此限定可支持和不可支持的结论。',
            },
            'evidence': '主张类型、主要比较、控制条件与合理替代解释。',
            'sources': ['coscientist', 'blade', 'edara'],
        },
        {
            'criterion_id': 'dat-01',
            'dimension': '数据、信息与真值',
            'title': '证据条件与主张性质',
            'requirement': '保留原始条件和限定语，区分来源结论、作者假设、反证和未知。',
            'anchors': {
                'not_met': '捏造支持、掩盖直接反证，或将明显不适用的来源当作当前结论证明。',
                'major_gap': '引用存在，但关键限定、适用差异或作者外推没有说明。',
                'stage_adequate': '关键主张能定位来源和条件，支持、冲突与未知清楚，未证实外推被标为待检验。',
                'well_supported': '依据相关支持和反对材料说明适用边界，并给出解决关键不确定性的可检查路径。',
            },
            'evidence': '来源陈述、qualifiers、原子条件、正文主张及证据使用说明。',
            'sources': ['coscientist', 'edara'],
        },
        {
            'criterion_id': 'dat-02',
            'dimension': '数据、信息与真值',
            'title': '信息边界与参考依据',
            'requirement': '明确参与者可见信息，以及真值、参考答案或人工标签如何形成。',
            'anchors': {
                'not_met': '参考答案泄漏给被评对象，或只用同一生产者的自报结果作真值。',
                'major_gap': '可见信息或标签来源不明，无法排除循环判断和关键泄漏。',
                'stage_adequate': '信息边界、数据用途和参考依据清楚，关键判断可独立核对。',
                'well_supported': '对关键参考质量及可能泄漏有具体核验，并记录剩余不确定性。',
            },
            'evidence': '数据用途、输入字段、标签或参考来源及核验方式。',
            'sources': ['edara', 'blade'],
        },
        {
            'criterion_id': 'ana-01',
            'dimension': '规模、分析与结论',
            'title': '分析一致性',
            'requirement': '分析单位、独立样本、重复、聚合、指标方向及跨材料参数一致。',
            'anchors': {
                'not_met': '把重复当独立样本、比较方向颠倒或使用等价聚合冒充独立验证，导致核心解释不成立。',
                'major_gap': '关键单位、计数或聚合定义不全，或关联材料存在待解决的不一致。',
                'stage_adequate': '单位、计数、方向和计算定义一致，参数可以追到责任作者的材料。',
                'well_supported': '除一致性外，还说明缺失、依赖和重复的处理，以及它们对解释的影响。',
            },
            'evidence': '科学定义、调用安排、聚合定义、主要比较和参数绑定。',
            'sources': ['edara', 'blade'],
        },
        {
            'criterion_id': 'ana-02',
            'dimension': '规模、分析与结论',
            'title': '结论与证据相称',
            'requirement': '规模和分析支持当前限定主张，说明不确定性；不要求固定最低样本量或正向结果。',
            'anchors': {
                'not_met': '用有限或不相关观察宣称普遍效果，或根据不利结果事后改研究性质掩盖失败。',
                'major_gap': '主张范围、规模依据或不确定性说明缺失，无法判断结论能支持到哪里。',
                'stage_adequate': '有限设计支撑有限主张，规模用途和局限清楚，阴性或不确定结果可如实解释。',
                'well_supported': '规模与目标精度或覆盖需求有具体联系，并说明哪些新增主张需要新数据或协议。',
            },
            'evidence': '允许主张、分析单位、规模理由、不确定性与升级条件。',
            'sources': ['registered_reports', 'edara'],
        },
        {
            'criterion_id': 'res-01',
            'dimension': '资源、实现与复用',
            'title': '资源选择与适用性',
            'requirement': '资源与问题匹配，复用条件和缺口明确，自建有实际理由。',
            'anchors': {
                'not_met': '假定不可用资源已经可用，或资源明显不能支撑所提设计。',
                'major_gap': '只有资源名称，没有适用性、可获得性或关键依赖说明。',
                'stage_adequate': '合理候选、选择理由、复用条件及待验证资源明确；需要自建时理由具体。',
                'well_supported': '已核对关键资源身份与兼容性，说明替代方案和剩余实现缺口。',
            },
            'evidence': '候选数据或框架、已验证资源及准备需求；不虚构本系统尚未提供的自主检索能力。',
            'sources': ['researchagent', 'edara'],
        },
        {
            'criterion_id': 'res-02',
            'dimension': '资源、实现与复用',
            'title': '最小可执行方案',
            'requirement': '关键实现、依赖、费用和停止条件可检查；允许准备阶段解决明确工程未知。',
            'anchors': {
                'not_met': '核心步骤无法执行，或依赖超出已授权预算和能力且未处理。',
                'major_gap': '关键接口、成本或停止规则缺失，执行者必须替作者决定科学方案。',
                'stage_adequate': '当前阶段的执行路径和成本范围清楚，工程未知有责任阶段，简单方案足以回答问题。',
                'well_supported': '关键依赖已验证，成本与失败处理可核对，额外复杂度有明确必要性。',
            },
            'evidence': '方法、协议、准备需求、预算及停止条件；声明不是权限。',
            'sources': ['researchagent', 'edara'],
        },
        {
            'criterion_id': 'val-01',
            'dimension': '验证与反馈',
            'title': '独立核验路径',
            'requirement': '关键结果有可检查来源、分析或复现路径，不能只用作者自评证明成功。',
            'anchors': {
                'not_met': '只凭成功状态、输出哈希或生产者自报宣称科学正确。',
                'major_gap': '提出验证目标，但缺少关键参考、独立性说明或可执行核验方式。',
                'stage_adequate': '关键量有适当的独立参考、重算或核验方案，与当前主张匹配。',
                'well_supported': '核验覆盖主要失败模式，明确参考自身的边界及冲突处理。',
            },
            'evidence': '参考来源、核验方法、分析定义及可追溯制品。',
            'sources': ['edara', 'blade'],
        },
        {
            'criterion_id': 'val-02',
            'dimension': '验证与反馈',
            'title': '结果到修订的联系',
            'requirement': '说明关键结果将影响哪些主张、条件或方案，以及何时补证、改方法或停止。',
            'anchors': {
                'not_met': '任何结果都宣称支持原主张，或通过改状态隐藏失败。',
                'major_gap': '只有继续优化等笼统表述，没有结果对应的判断或后续动作。',
                'stage_adequate': '支持、阴性或不确定结果有相应解释和下一步依据，允许有依据地停止。',
                'well_supported': '能定位结果影响的关键主张，保留未受影响内容，并说明何种新证据会改变判断。',
            },
            'evidence': '结果解释、修订/补证/停止条件及既有未解决问题；本轮不声称已完成 M5 再实验。',
            'sources': ['coscientist', 'registered_reports', 'edara'],
        },
    ],
    'approval': {
        'decision': 'approved',
        'date': '2026-10-09',
        'verbatim': '符合，按当前草案冻结 v1',
        'reviewed_file_sha256': 'c0e16bb3e78eac980eb1051aea1160093fa113525b5be3d6f3e830ea6b8d2122',
    },
}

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
    spec = deepcopy(V1_SPEC)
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
        'scope_guard': V1_SPEC['stage_policy']['scope_guard'],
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

REVIEWER_SEAT_ROLES = (
    'novelty_advocate',
    'rigor_falsifiability',
    'feasibility_pilot_auditor',
)


def _build_v11_questions() -> dict:
    q = deepcopy(QUESTIONS)
    q['idea']['prb-02'] = (
        QUESTIONS['idea']['prb-02']
        + ' 核查所提机制或检验场景是否相对入库先行工作具备非显而易见的知识增量；'
        '若核心主张与单篇已入库论文的核心结论或常规基线诊断高度重叠，或在修订中发生将创新机制削弱为平庸安全基线的'
        '保守坍缩（conservative_collapse），须在 prb-02 明确指出并给出保留新颖增量的修改方向。'
    )
    q['proposal']['prb-02'] = (
        QUESTIONS['proposal']['prb-02']
        + ' 确认整合稿完整保留了上游的跨论文机制/场景增量，未在多轮修订中发生保守坍缩，并在正文中以具名第三人称引用'
        '将本方案与最相近的已入库先行工作清晰区隔。'
    )
    q['experiment_plan']['dat-02'] = (
        QUESTIONS['experiment_plan']['dat-02']
        + ' 若附带可选探索性预实验 pilot_probe，须核验 pilot_split_id 与主验证 dataset_split_id 严格隔离，'
        '且预实验结果不得被当作确认性主假设的实证支持。'
    )
    q['experiment_plan']['res-02'] = (
        QUESTIONS['experiment_plan']['res-02']
        + ' 核查实验计划是否清晰区分精炼的核心决定性检验（Core Decisive Test）与可选扩展消融（Optional Extended Ablations），'
        '并确保三段 GPU-hour 账本严格在预算上限内；若附带 pilot_probe，须执行必要性反向审计：'
        '若主假设原本即可在预算内由核心检验直接回答、或不确定性可由文献与解析推导解决，须以 unnecessary_pilot_shortcut 拒绝冗余预实验。'
    )
    return q


V11_QUESTIONS = _build_v11_questions()

V11_AUTHOR_GUIDANCE = {
    **AUTHOR_GUIDANCE,
    'idea': (
        AUTHOR_GUIDANCE['idea']
        + ' Contrast the mechanism explicitly against at least two distinct admitted papers when available, '
        'and during revisions preserve the distinctive scenario/mechanism delta against conservative collapse.'
    ),
    'experiment_plan': (
        AUTHOR_GUIDANCE['experiment_plan']
        + ' Structure confirmatory work cleanly into a lean Core Decisive Test (targeting <=50-60% of compute budget) '
        'plus conditional Optional Extended Ablations. Attach an optional bounded pilot_probe (<=15-20% budget, '
        'strictly disjoint pilot_split_id, quantitative Go/Pivot/Kill thresholds) ONLY when a concrete, '
        'literature-unresolvable empirical uncertainty has high Value of Information; never attach a pilot as a shortcut.'
    ),
}


def _build_v11_spec() -> dict:
    spec = deepcopy(SPEC)
    spec.update(schema_version='edara.stage-rubrics/v11', version='v11')
    spec['approval'] = {
        'decision': 'role_rebalanced_panel_pilot_and_tiered_plan_v22',
        'date': '2026-11-28',
        'scope': (
            'Role-balanced 3-seat blind review (novelty_advocate, rigor_falsifiability, feasibility_pilot_auditor), '
            'anti-conservative-collapse scrutiny, embedded pilot_probe anti-shortcut audit, and tiered budget ledger.'
        ),
    }
    spec['stage_policy']['acceptance_questions'] = V11_QUESTIONS
    spec['stage_policy']['authoring_guidance'] = V11_AUTHOR_GUIDANCE
    spec['stage_policy']['panel_role_protocol'] = 'review-panel-roles/v1'
    spec['stage_policy']['reviewer_seat_roles'] = list(REVIEWER_SEAT_ROLES)
    return spec


V11_SPEC = _build_v11_spec()


def projection(stage: str, *, version: str = 'v10') -> dict:
    """Project assigned criteria, anchors, questions, guidance and core gates for one stage."""
    base_spec = V11_SPEC if version == 'v11' else SPEC
    base_questions = V11_QUESTIONS if version == 'v11' else QUESTIONS
    base_guidance = V11_AUTHOR_GUIDANCE if version == 'v11' else AUTHOR_GUIDANCE
    value = deepcopy(base_spec)
    by_id = {item['criterion_id']: item for item in value['criteria']}
    value['criteria'] = [by_id[key] for key in base_questions[stage]]
    policy = value['stage_policy']
    policy['acceptance_questions'] = {stage: deepcopy(base_questions[stage])}
    policy['calibration_examples'] = {stage: deepcopy(policy['calibration_examples'].get(stage, []))}
    policy['authoring_guidance'] = {stage: base_guidance.get(stage, CALIBRATION)}
    policy['core_criterion_ids'] = {stage: list(CORE_CRITERIA_BY_STAGE.get(stage, ()))}
    return value
