# 架构与实现边界

主代码位于 `src/edara`。本项目保留当前 v2 组件与必要共享能力，不包含旧 Stage 编排、v1 Store、历史读取或旧运行工厂。

## 状态与执行

`AgentStateStoreV2` 使用 SQLite DELETE journal、FULL 同步与内容寻址对象。StateRef 绑定提交，ObjectRef 绑定类型、schema 与内容；固定 StateReadView 限制读取范围。对象、事件和提交链为权威数据，查询投影可在完整审计后重建。

任务、计划、执行、调用和领域转移使用显式注册的 codec 与 validator。模型 journal 区分准备、发送、结果保存及科学提交；结果不明时不自动重发。保存的原始响应、模型额度和费用预留可在恢复时复用。

已经收到但正文为空的响应保持 received，不生成决策或科学提交。控制层保存独立的空响应暂停原因；恢复不更换原请求或重复调用。格式探测与研究执行共用响应读取、费用与 Policy 输出验证规则，探测不取得研究状态写入权。

原生 Kernel 根据固定计划生成动作并准备输入；协调器只推导动作、归约与失效范围。NativeResearchLoop 复用单步选择和执行实现持续 W11 控制、暂停与恢复。运行装配注册控制和网络验证器，累计额度从持久化调用、决策、Skill 准备和实际网络记录读取。

网络预留同时服从单请求与累计上限，剩余额度可用于下一次有界读取。检索层不将本地预算或状态完整性错误归类为来源不可用；预算暂停由 Loop 处理，完整性错误保持错误语义。

ResearchWorkspaceV2 保存研究制品与原始字节。研究 Skill 依赖结构化 workspace 协议，不依赖旧文件 Workspace。TechnicalAtom 校验与 PDF 解析是必要共享能力，文件中的 Stage 命名不代表存在旧控制器。

原生回溯记录绑定触发尝试、源状态、失效后代和保留前缀；恢复路线已提供不等于科学问题已解决。原生来源 Evidence 随研究执行提交；W11 独立完成事务重新核对固定状态的图、覆盖和完整有效 Evidence。原生 Proposal 沿用该提交路径；统一入口由 `cli.py` 和 `runtime.py` 装配。

## 记忆与 Proposal

记忆检索包含 FTS/CJK、可选本地 dense embedding、关系扩展和上下文胶囊。`research_memory_sources.py` 从任务输入、已提交研究制品及依赖状态推导文本范围和角色权限；`research_context.py` 将这些材料装入实际模型请求。失效材料通过显式历史视图读取，不能凭调用方标签重新取得权限。

Proposal 模型端口及制品变换保留输入、评审与调用 receipt 语义。原生 Stage 3 使用 v2 EvidenceView，已有生成、评审、修订和补证接口；统一运行装配与真实验收分别进行。摘要、相似度和 fixture 不生成科学权威结论。

## 迁移身份

公共包提供显式组件导入和 `edara-agent` 命令，无旧包导出或旧命令入口。提取保持已有 canonical 编码与领域规则；模块来源 hash 变化只适用于新运行注册身份，不改写旧 run。来源映射与功能登记分别记录提取依据和验收范围。

## Harness 的控制权

E-DARA 使用自己的 Harness。模型在当前允许的动作中选择研究方向，不能直接改变任务权限、评审结论、预算或存储。最小研究计划先满足可执行性，后续依据材料补充；不要求一次生成完美 Proposal，也不固定生成三套候选。

`CampaignLedger` 为有统一费用上限的验收复用收费账本，分别约束研究和隔离评价，持久化跨 run 的请求及费用身份。它不参与科学状态归约。固定视图从本 run 的调用和冻结费率计算费用；共享余额另外读取，发送前由共享账本再次预留。已保存响应只有匹配 run、请求 hash 与原预留时才能结算，结算后再次重启仍可读取。

| 组件 | 职责和边界 | 实现入口 |
| --- | --- | --- |
| TaskRoot / Plan | 冻结目标、输入、身份、权限和预算；增量维护依赖及节点状态 | `task_state.py`、`plan_state.py` |
| Kernel | 推导合法动作，验证当前焦点与研究规则，交给独立角色处理评审 | `research_kernel.py`、`proposal_kernel.py` |
| Coordinator | 产生动作草案、输入引用、节点变化、失效候选和阻塞信息；不调用模型、Skill 或 Store.commit | `research_capability_routing.py`、`proposal_capability_routing.py` |
| Policy | 从状态和义务生成的合法动作中提出选择，绑定 StateRef 与实际上下文 | `native_policy.py`、`policy.py`、`turn_state.py` |
| Loop | 复用单步接口持续执行，持久化暂停、恢复、完成及累计资源 | `native_loop.py`、`run_control.py`、`network_state.py` |
| Store | 保存不可变对象与增量提交，在事务中执行注册验证器 | `store_v2.py` |
| Reviewer | 独立科学评审，报告具体问题及其来源；不自行决定失效范围 | `research_model_ports.py`、`proposal_model_ports.py` |
| Completion checker | 从固定材料重新推导 W11 或 Proposal 结论，与控制状态原子保存 | `completion_checks.py`、`run_control.py`、`native_proposal_state.py` |

上述 Python 文件均位于 `src/edara/agent`。原生循环按冻结任务目标选择 W11 或 Proposal Kernel；两者共用选择、执行和提交路径。原生 Evidence 绑定 Skill 消费已提交的 W11 gate，生成使用 StateRef 和 ObjectRef 的完整证据视图。固定 `NativeRoutingState` 只读取同一提交，`ResearchArtifactReadView` 只暴露当前可见或明确传入的待提交制品。Coordinator 不取得可变 Store。

一次研究动作的数据流是：固定视图 → Kernel/Coordinator 推导候选 → 自动动作或 Policy 选择 → 保存决策与调用准备 → Skill 执行 → 保存原始响应与结果 → 领域验证 → Loop 原子提交 → 下一固定视图。Reviewer 的拒绝是研究输入，不能由结构修复改为通过。Completion checker 的结果由独立交付事务保存；Proposal 任务中的 W11 gate 不结束研究。

## 原生 Stage 0 的决策边界

原生运行只预置课题整理。随后从已提交材料推导可用能力和输入绑定，Policy 选择规划查询、执行查询、归一化或合并候选、独立筛选、确认短名单或暂停。可用动作不会自动成为待执行计划；只有选中的能力进入计划。选择后的机械执行沿用同一 Loop 路径。能力清单与材料前提由 Kernel 检查，模型不能跳过评审、改预算或伪造来源。

规划决策、节点变化与带来源引用的研究请求原子绑定。研究意图由已提交请求读取，并传给查询生成端口；恢复复用原决策。检索空结果、提供方不可用和筛选拒绝保留原始 receipt 与失败尝试，后续选择以追加节点版本替代已失败的工作，不改写历史或清空有效来源。测试注入标记不决定原生 Stage 0 的恢复资格。

候选集合可以由一个检索结果归一化，也可以在一次 Skill 调用中合并所选的多个来源。阅读选择和全文获取消费所选评审实际绑定的候选集合，不隐式改用全局最近的集合。查询数量受现有上限约束，不要求固定两条；arXiv 适配器将词和带引号短语逐项绑定查询字段。

Stage 0 和首次原子焦点形成前的 Stage 1 使用材料驱动的选择。Stage 2–3 仍有按既有规则推导的研究顺序；有修订分支不等于已经完成全链自主规划。详见[决策权审查清单](../evaluation/manifests/decision-authority-audit-v1.json)。

## Stage 1 的材料选择

原生 Stage 0–1 的 Policy 输入使用参数化能力菜单和固定材料目录，模型只返回所选能力动作、材料标识和研究意图。Kernel 从目录绑定生成计划节点；节点和完整来源仍在原生事务中保存。身份合并支持多个已提交结果，论文与章节可选择子集，不展开所有组合。已发送请求的目录随上下文保存，恢复不重新解释材料标识。

阅读选择与整体检索完成分开：`reading_selection.py` 保留每篇 accepted、support_only 或 rejected 评审及未解决问题；辅助来源可以阅读，未选择不等于拒绝。当前 Skill 接口中的 shortlist 引用可指向显式版本的阅读选择，读取器按 schema 校验，不能把它解释为旧短名单整体通过。阅读之后的原子评审、来源 Evidence 和 W11 完成各自判断。

原子规划同时读取论文信息、已选章节的明确预览和当前研究意图；完整原文由提取与来源校验消费，预览不是证据。模型按相关性、迁移价值、新信息和预算分配角色、提取上限及理由，允许跳过，单次上限不代表整篇论文的永久数量。新技术原子契约允许低主题相关性，旧契约保持历史含义。提取为零时记录结果并返回研究选择，不调用空集科学评审。原子焦点可以选择同一已评审集合的任意合格子集；跨集合焦点合成不在当前接口中隐式发生。

`atomization_planning.py` 基于当前短名单、解析来源、选段和原子评审推导可选动作。Policy 可以选择单篇或一组来源、按问题排序段落或指定完整章节、调整抽取意图、选定已评审原子的研究焦点，也可回到现有查询能力寻找另一来源。代码不预先把这些可选动作全部加入计划。

选择沿用现有 turn 与计划事务，原子化保存明确材料身份和研究意图。协调器从所选节点的依赖链读取解析内容、短名单及原子集合，不以另一分支的最近制品代替。原子计划消费持久化剩余额度；来源与章节必须属于所选固定状态。下载后的解析、已选原子计划的执行及其独立评审可自动推进。

指定章节保留该章节全部片段；问题排序仍是确定性检索辅助，Proposer 从送入的片段中选择原文条款并抽取内容。评审拒绝保留原结果，后续选择可改读章节、修改抽取意图或换来源。焦点选择只能使用独立评审通过的合格原子，其他已接受原子仍作为支持或上下文保留；形成焦点不是完整 Evidence 或 W11 验收。

## Stage 0–3 能力与配套

Stage 用于研究制品分组；当前代码仍有研究顺序约束，按上述边界逐项审查和修正。四个 Capability Pack 沿用同一个 SkillSpec、SkillPort 和 Registry。[迁移时的 Skill 清单](../evaluation/manifests/agent-skill-inventory-v1.json) 保留当时的输入、输出、权限及接线边界；后续原生绑定与补证契约以当前 SkillSpec、功能登记和测试为准，不改写历史清单。

| Pack | 研究职责 | 配套与限制 |
| --- | --- | --- |
| LiteratureDiscovery | 课题整理、查询规划、检索、身份合并、筛选、短名单复核 | 显式注入 `SearchAdapter` 和 `LiveLiteratureProvider`；模型端口承担课题与查询建议 |
| FullTextAtomization | 全文获取、解析、段落选择、原子提取计划、TechnicalAtom 提取/评审与焦点选择 | `LiveFullTextAcquisition`、本地 PDF 解析和 TechnicalAtom 校验；解析资源需预先准备 |
| EvidenceGraph | 查询补证、来源陈述、关系评审、图构建、覆盖与 EvidenceGap | 原生来源 Evidence 与研究事务共同提交；完整所需集合由 W11 gate 检查 |
| ProposalDesign | 问题锚定、假设与竞争假设、选择、方法、最小实验、评审、局部修订、执行卡与 Proposal 包 | 原生 EvidenceView、执行提交及独立完成检查共用 v2 Store；统一运行装配和真实验收另行进行 |

`src/edara/search` 保留 arXiv/OpenAlex 检索及有界全文获取实现，网络策略、缓存和请求预算由调用方显式提供；适配器不会创建旧 Agent run。`research_model_ports.py` 和 `proposal_model_ports.py` 持有 Python prompt 与输出验证规则。旧 Markdown Skill 包没有运行时消费者，不作为第二套规则来源恢复；每个旧资源的对应关系或排除理由见 [完整性清单](../evaluation/manifests/agent-migration-completeness-v1.json)。

## 状态、调用和回溯语义

控制对象、事件、调用生命周期与版本是权威记录，内容寻址的大型制品保存原始字节。数据库对象引用不是文件路径。完整 PlanGraph 由节点投影按需构建；不为旧消费者逐轮保存全量图。提交先保存并校验内容，再在短事务内检查 expected-head、引用及领域规则，最后同时更新提交链与热读投影。未提交对象不表示科学结果已生效。

Checkpoint 使用已有几何间隔及显式终态接口，热读使用投影；历史重建仍有线性扫描边界。启动和恢复执行完整审计，运行中执行增量验证及读取校验。索引和 checkpoint 都不能替代完整性证据。所有当前格式、序列化和默认值以代码及结构化配置为准。

局部回溯区分研究假设错误、负结果、环境失败、调用不确定、权限和预算不足。Coordinator 返回受影响的后代；Kernel/领域验证器确认，Loop 提交 PivotCase 和替换计划。已验证且不依赖问题的前缀继续有效。原尝试、原 verdict、原负结果和原来源保留，后续通过追加记录解释修订，不覆盖历史。

Proposal 规则保留假设、方法和实验三个不同修订范围，以及补证、重查已解析全文、缩小命题、换竞争假设、资源阻塞和暂停的区别。具体缺口进入来源抽取请求；新的关系仍须独立评审。补证保留原有有效 Evidence，替换旧图和 Proposal 后缀；局部设计修订按问题归属替换后缀。缺少可执行前驱时明确暂停或失败，不伪造绑定、评审或修订记录。路径是否已验收，以对应结构化记录为准。

## 记忆与科学证据

单 run 记忆分为当前任务上下文、不可变研究材料、可重建检索投影和实际发送的 ContextCapsule。借鉴 Letta 的常驻/按需分层、Zep/Graphiti 的来源与时间关系、MemOS 的生命周期、Mem0 的多信号检索；不接入这些框架的控制器，也不把摘要或向量结果提升为 Evidence。

检索先按 run、角色、固定提交、研究范围和有效性过滤，精确读取当前义务必须消费的证据，再结合全文/向量排名及显式关系补充支持、反例与边界材料。原生适配读取制品中的具体文本位置，关联边只从正式 Evidence 推导，不复制原文建立第二套事实。新合法尝试重新使用同一来源字节时，记忆可按当前已验证生产者重新可见；这不会恢复已失效的 Evidence。

Policy 可检索研究历史；Reviewer 的检索来源限于本次准备调用明确引用的候选及其来源闭包。研究侧自评和 Judge 材料不会成为 Reviewer 检索来源。复审的原问题与修改依据由评审调用的显式输入提供。固定依赖已失效时，即使派生索引尚未同步，也不能继续将旧活跃条目送入模型。

ContextCapsule v2 保存完整来源引用，模型消息使用紧凑引用序号；检索材料预算与模型完整请求预算分开核对。原生上下文验证器重新检查必需来源、角色及 token 上界。v1 胶囊继续保留历史含义，恢复已发送调用时复用原请求与胶囊，不重新检索。必要依据超预算时暂停，不能删除反例或限制条件来凑预算。

## 组件装配与真实验收边界

| 后续任务 | 已有输入与规则 | 待建立接口与验收案例 |
| --- | --- | --- |
| T3 Evidence 的消费者 | 原生来源 Evidence、固定视图及来源/失效验证 | 统一入口保持完整集合和历史来源；真实回溯单独观察 |
| T4 W11 控制的后续装配 | 持续执行、累计资源、暂停/恢复、PivotCase 和独立完成事务 | 统一入口装配持续控制和真实端口；中断不得重置额度或把未完成变成完成 |
| T5 记忆的后续装配 | 原生来源适配、FTS/dense/关系查询、角色上下文与调用绑定 | 配置绑定本地模型资源并装配运行入口；真实资源准备与混合检索独立验收 |
| T6 Stage 3 的后续装配 | 原生 EvidenceView、Proposal codec、执行验证、W11 非终态 gate 和来源/因果验证 | 统一入口装配；真实 Stage 3 → W11 → Stage 3 的观察与离线固定路线分别报告 |
| T7 入口 | Store 审计、索引重建、组件和纯评价规则 | run/resume/status/audit/rebuild-index/export 与隔离评价包已有入口；安装验收不替代真实科研验收 |

上述能力通过原生入口装配，命令存在与安装包、真实运行验收分别记录。`completion_checks.evaluate_evidence_state` 从固定视图选取原生有效 Evidence，检查指定图的完整关系覆盖；材料级旧接口仍用于独立规则测试。纯检查函数不写 Store，W11 和 Proposal 完成由控制事务验证器重新推导并保存。Proposal 原始评审响应与保存的 verdict 再次核对，不能把原始拒绝改写为通过。

`runtime_registration.py` 固定新命令运行的 codec 与领域验证器。`runtime_config.py` 校验显式角色、资源和目标上限；`runtime.py` 捕获输入、配置、SkillSpec 与包源码身份，再装配同一 NativeResearchLoop。恢复使用原 run 的配置与注册，拒绝源码漂移。课题原始字节保留在 run 内，其 hash 与已提交课题绑定；状态、审计和导出不装配模型。`runtime_export.py` 确定性输出当前或指定历史状态的原生制品与审计引用，不生成旧 checkpoint。

## 原生来源 Evidence

`evidence_state.py` 在已有研究事务内，从关系评审输出推导来源 Evidence。关系、来源片段、TechnicalAtom、查询范围、Reviewer receipt 与实际持久化响应必须一致；来源材料必须由声明依赖中的执行产生。支持、反例及边界分别保留，评审不足的材料不进入有效集合。“有效”表示该评审关系在绑定范围内可用，不表示研究结论或实验效果已经证明。

Evidence 使用原生 ObjectRef/StateRef，身份绑定 run、关系和来源尝试；状态变化追加版本。节点失效或被替代时，同事务使关联 Evidence 失效并保存触发尝试，其他分支保持原引用。单纯覆盖缺口保留已验证证据。补充全文生成的陈述显式依赖既有原子焦点和证据查询，防止丢失适用范围的来源。

`read_evidence` 只读取传入固定视图的集合，可按目标原子过滤；历史查询传入旧 StateRef 的视图。失效版本只能显式读取，不自动复活；新尝试建立新证据。原始来源、原 verdict 和旧版本保持原义。损坏是完整性错误，不是科学反例。

新增领域 codec/validator 由运行装配显式注册，NativeResearchLoop 必须具备该注册。较低层的历史组件 fixture 可以保持原冻结注册，但不产生原生 Evidence，也不能作为当前 NativeResearchLoop 运行。原生 Proposal 通过独立的 v2 EvidenceView 契约消费来源 Evidence，旧格式纯契约保留历史含义。

候选身份归并优先使用稳定标识。仅标题、首位作者和年份相同，但 DOI 或数据库标识不兼容的记录分别保留；弱元数据不能把不同发表版本拼接成一个来源。相同稳定标识下的矛盾仍作为身份错误报告。
