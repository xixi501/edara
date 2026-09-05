# 架构与实现边界

主代码位于 `src/edara`。本项目保留当前 v2 组件与必要共享能力，不包含旧 Stage 编排、v1 Store、历史读取或旧运行工厂。

## 状态与执行

`AgentStateStoreV2` 使用 SQLite DELETE journal、FULL 同步与内容寻址对象。StateRef 绑定提交，ObjectRef 绑定类型、schema 与内容；固定 StateReadView 限制读取范围。对象、事件和提交链为权威数据，查询投影可在完整审计后重建。

任务、计划、执行、调用和领域转移使用显式注册的 codec 与 validator。模型 journal 区分准备、发送、结果保存及科学提交；结果不明时不自动重发。保存的原始响应、模型额度和费用预留可在恢复时复用。

原生 Kernel 根据固定计划生成动作并准备输入；协调器只推导动作、归约与失效范围。NativeResearchLoop 复用单步选择和执行实现持续 W11 控制、暂停与恢复。运行装配注册控制和网络验证器，累计额度从持久化调用、决策、Skill 准备和实际网络记录读取。

ResearchWorkspaceV2 保存研究制品与原始字节。研究 Skill 依赖结构化 workspace 协议，不依赖旧文件 Workspace。TechnicalAtom 校验与 PDF 解析是必要共享能力，文件中的 Stage 命名不代表存在旧控制器。

原生回溯记录绑定触发尝试、源状态、失效后代和保留前缀；恢复路线已提供不等于科学问题已解决。原生来源 Evidence 随研究执行提交；W11 独立完成事务重新核对固定状态的图、覆盖和完整有效 Evidence。原生 Proposal 运行和统一入口仍待接通。

## 记忆与 Proposal

记忆检索包含 FTS/CJK、可选本地 dense embedding、关系扩展和上下文胶囊。来源必须明确可见且允许当前角色读取，失效材料只在显式历史查询中读取。研究制品的生产 ACL 适配与上下文装配尚未接通。

Proposal 模型端口及纯制品变换保留输入、评审与调用 receipt 语义。旧 snapshot 到 Evidence 的绑定入口不迁移；原生 Stage 3 仍须在后续任务中接通。摘要、相似度和 fixture 不生成科学权威结论。

## 迁移身份

公共包只提供显式组件导入，无旧包导出或命令入口。提取保持已有 canonical 编码与领域规则；模块来源 hash 变化只适用于新运行注册身份，不改写旧 run。来源映射与功能登记分别记录提取依据和验收范围。

## Harness 的控制权

E-DARA 使用自己的 Harness。模型在当前允许的动作中选择研究方向，不能直接改变任务权限、评审结论、预算或存储。最小研究计划先满足可执行性，后续依据材料补充；不要求一次生成完美 Proposal，也不固定生成三套候选。

| 组件 | 职责和边界 | 实现入口 |
| --- | --- | --- |
| TaskRoot / Plan | 冻结目标、输入、身份、权限和预算；增量维护依赖及节点状态 | `task_state.py`、`plan_state.py` |
| Kernel | 推导合法动作，验证当前焦点与研究规则，交给独立角色处理评审 | `research_kernel.py`、`proposal_kernel.py` |
| Coordinator | 产生动作草案、输入引用、节点变化、失效候选和阻塞信息；不调用模型、Skill 或 Store.commit | `research_capability_routing.py`、`proposal_capability_routing.py` |
| Policy | 从状态和义务生成的合法动作中提出选择，绑定 StateRef 与实际上下文 | `native_policy.py`、`policy.py`、`turn_state.py` |
| Loop | 复用单步接口持续执行，持久化暂停、恢复、完成及累计资源 | `native_loop.py`、`run_control.py`、`network_state.py` |
| Store | 保存不可变对象与增量提交，在事务中执行注册验证器 | `store_v2.py` |
| Reviewer | 独立科学评审，报告具体问题及其来源；不自行决定失效范围 | `research_model_ports.py`、`proposal_model_ports.py` |
| Completion checker | 独立检查材料，W11 控制验证器重新推导结果并原子保存交付；Proposal 接线待完成 | `completion_checks.py`、`run_control.py`、`proposal_contracts.py` |

上述 Python 文件均位于 `src/edara/agent`。Proposal Kernel 和 Coordinator 可单独检查固定状态，但尚未装配进原生运行循环；它们不会恢复旧 Evidence 绑定 Skill。固定 `NativeRoutingState` 只读取同一提交，`ResearchArtifactReadView` 只暴露当前可见或明确传入的待提交制品。完整控制接线不能把可变 Store 重新交给 Coordinator。

一次研究动作的数据流是：固定视图 → Kernel/Coordinator 推导候选 → 自动动作或 Policy 选择 → 保存决策与调用准备 → Skill 执行 → 保存原始响应与结果 → 领域验证 → Loop 原子提交 → 下一固定视图。Reviewer 的拒绝是研究输入，不能由结构修复改为通过。Completion checker 接收材料返回结果；未来由独立交付事务保存该结果。

## Stage 0–3 能力与配套

Stage 是研究制品的分组，不驱动旧式固定编排。四个 Capability Pack 沿用同一个 SkillSpec、SkillPort 和 Registry。逐项输入、输出、权限、失败模式、执行角色、测试与接线边界见 [Skill 清单](../evaluation/manifests/agent-skill-inventory-v1.json)。

| Pack | 研究职责 | 配套与限制 |
| --- | --- | --- |
| LiteratureDiscovery | 课题整理、查询规划、检索、身份合并、筛选、短名单复核 | 显式注入 `SearchAdapter` 和 `LiveLiteratureProvider`；模型端口承担课题与查询建议 |
| FullTextAtomization | 全文获取、解析、段落选择、原子提取计划、TechnicalAtom 提取/评审与焦点选择 | `LiveFullTextAcquisition`、本地 PDF 解析和 TechnicalAtom 校验；解析资源需预先准备 |
| EvidenceGraph | 查询补证、来源陈述、关系评审、图构建、覆盖与 EvidenceGap | 关系评审和原生来源 Evidence 已接入研究事务；完整交付控制仍待接通 |
| ProposalDesign | 问题锚定、假设与竞争假设、选择、方法、最小实验、评审、局部修订、执行卡与 Proposal 包 | 纯 Skill 和端口可用；当前缺少原生 EvidenceView 生成与持久化接线 |

`src/edara/search` 保留 arXiv/OpenAlex 检索及有界全文获取实现，网络策略、缓存和请求预算由调用方显式提供；适配器不会创建旧 Agent run。`research_model_ports.py` 和 `proposal_model_ports.py` 持有 Python prompt 与输出验证规则。旧 Markdown Skill 包没有运行时消费者，不作为第二套规则来源恢复；每个旧资源的对应关系或排除理由见 [完整性清单](../evaluation/manifests/agent-migration-completeness-v1.json)。

## 状态、调用和回溯语义

控制对象、事件、调用生命周期与版本是权威记录，内容寻址的大型制品保存原始字节。数据库对象引用不是文件路径。完整 PlanGraph 由节点投影按需构建；不为旧消费者逐轮保存全量图。提交先保存并校验内容，再在短事务内检查 expected-head、引用及领域规则，最后同时更新提交链与热读投影。未提交对象不表示科学结果已生效。

Checkpoint 使用已有几何间隔及显式终态接口，热读使用投影；历史重建仍有线性扫描边界。启动和恢复执行完整审计，运行中执行增量验证及读取校验。索引和 checkpoint 都不能替代完整性证据。所有当前格式、序列化和默认值以代码及结构化配置为准。

局部回溯区分研究假设错误、负结果、环境失败、调用不确定、权限和预算不足。Coordinator 返回受影响的后代；Kernel/领域验证器确认，Loop 提交 PivotCase 和替换计划。已验证且不依赖问题的前缀继续有效。原尝试、原 verdict、原负结果和原来源保留，后续通过追加记录解释修订，不覆盖历史。

Proposal 规则保留假设、方法和实验三个不同修订范围，以及补证、重查已解析全文、缩小命题、换竞争假设、资源阻塞和暂停的区别。收到缺口不等于已完成回溯；缺少原生 EvidenceView 或对应前驱执行时明确失败。T6 须在 T3/T4 契约上连接这些已有规则，不能伪造 `proposal.evidence.bind` 的执行历史。

## 记忆与科学证据

单 run 记忆分为当前任务上下文、不可变研究材料、可重建检索投影和实际发送的 ContextCapsule。借鉴 Letta 的常驻/按需分层、Zep/Graphiti 的来源与时间关系、MemOS 的生命周期、Mem0 的多信号检索；不接入这些框架的控制器，也不把摘要或向量结果提升为 Evidence。

检索先按 run、角色、固定提交、研究范围和有效性过滤，精确读取当前义务必须消费的证据，再结合全文/向量排名及显式关系补充支持、反例与边界材料。去重、排序和预算裁剪不能静默丢弃必要证据。当前索引、权限检查和胶囊组件可用，真实研究制品到 MemoryItem/ACL 的生产适配留给 T5。

## 尚待接通的契约

| 后续任务 | 已有输入与规则 | 待建立接口与验收案例 |
| --- | --- | --- |
| T3 Evidence 的消费者 | 原生来源 Evidence、固定视图及来源/失效验证 | T4 交付消费完整有效集合；T5 记忆接入；T6 原生 Proposal EvidenceView |
| T4 W11 控制的后续装配 | 持续执行、累计资源、暂停/恢复、PivotCase 和独立完成事务 | T7 装配真实端口与统一入口；中断不得重置额度或把未完成变成完成 |
| T5 记忆 | FTS/dense/关系查询、ContextCapsule、调用绑定 | 从研究制品生成有来源的记忆与 ACL，把实际上下文绑定模型请求；必要反例超预算必须明确报告 |
| T6 Stage 3 | Proposal Skills/端口/协调器/Kernel、纯前缀及来源/因果验证 | 原生 EvidenceView、Proposal codec 和执行验证、W11 非终态 gate；Stage 3 → W11 → Stage 3 保留最小有效前缀 |
| T7 入口 | Store 审计、索引重建、组件和纯评价规则 | 统一 run/resume/只读审计/评价包，原生制品确定性输出；不写旧 checkpoint 适配评价器 |

这些是后续接口要求，不是空实现。`completion_checks.evaluate_evidence_state` 从固定视图选取原生有效 Evidence，检查指定图的完整关系覆盖；材料级旧接口仍用于独立规则测试。纯检查函数不写 Store，W11 完成由 run_control 的事务验证器重新推导并保存；Proposal 的完整交付仍需 T6 接通。

## 原生来源 Evidence

`evidence_state.py` 在已有研究事务内，从关系评审输出推导来源 Evidence。关系、来源片段、TechnicalAtom、查询范围、Reviewer receipt 与实际持久化响应必须一致；来源材料必须由声明依赖中的执行产生。支持、反例及边界分别保留，评审不足的材料不进入有效集合。“有效”表示该评审关系在绑定范围内可用，不表示研究结论或实验效果已经证明。

Evidence 使用原生 ObjectRef/StateRef，身份绑定 run、关系和来源尝试；状态变化追加版本。节点失效或被替代时，同事务使关联 Evidence 失效并保存触发尝试，其他分支保持原引用。单纯覆盖缺口保留已验证证据。补充全文生成的陈述显式依赖既有原子焦点和证据查询，防止丢失适用范围的来源。

`read_evidence` 只读取传入固定视图的集合，可按目标原子过滤；历史查询传入旧 StateRef 的视图。失效版本只能显式读取，不自动复活；新尝试建立新证据。原始来源、原 verdict 和旧版本保持原义。损坏是完整性错误，不是科学反例。

新增领域 codec/validator 由运行装配显式注册，NativeResearchLoop 必须具备该注册。较低层的历史组件 fixture 可以保持原冻结注册，但不产生原生 Evidence，也不能作为当前 NativeResearchLoop 运行。旧格式纯契约及 Proposal 投影不自动接收原生 Evidence；T6 单独适配。
