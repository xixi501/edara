# 架构与制品契约

P24-X17 在既有 StateStore 之上定义五种阶段检查点：`literature.pdf.parse`、`literature.atom.review`、`proposal.evidence.bind`、`proposal.execution_card.compile` 和完整的 `experiment.subject_api.run`。检查点绑定生产执行的准确提交，要求执行 completed、节点 verified、决策完成、研究调用 committed、网络及 Subject 响应 received。原子全部被拒绝时，允许保存 completed 执行及科学拒绝导致的 failed 节点，供后续研究决策继续；不得把失败改为通过。它不是数据库用于加速重放的内部 checkpoint，也不由检索索引决定。

稳定检查点保留实际评审结果，包括全部原子被拒绝的结果；工程执行完成不等于科学接受。恢复不会把 `revision_required` 改成 accepted，后续科学 Gate 仍然适用。

`stage_checkpoints.py` 从权威历史导出检查点，绑定全部源码、配置及材料引用；`changes` 和 `preview` 显式记录修复影响。恢复复制准确事件前缀和可达 CAS，保留原引用身份，以当前 codecs 和全部领域 validators 完整重放并重建投影。只在独立目录追加 `checkpoint_continuations` capsule 和 paused 控制事务，不改写已存在的任务权限、预算、评审或状态。

研究 `run_id` 与旧 StateRef 保持不变，新 `branch_id` 区分执行和 campaign scope。当前视图使用最近续接记录的源码绑定，历史视图使用其当时绑定。跨分支响应复用必须匹配原调用、请求 hash 和祖先费用 scope；新增请求单独预留，原失败及预留仍在同一 campaign。恢复完成标记发布前禁止 resume，发布后只允许被冻结的新源码继续。`cooperative_pause.py` 的持久请求在既有发送边界和调度循环中处理，不另建调度器。

P24-X16 将原生 `evidence.statement.extract` 升为 Skill v3。初始证据查询完成后，代码把当前有效的全部解析节点冻结为提取节点的直接依赖，调用输入显式记录 `parsed_index_sha256s`；Skill 只读取这组集合并按制品哈希去重。定向补读仅绑定选中的解析依赖，失效或后来新增的来源不会隐式进入已准备调用。来源范围由状态和调用契约确定，关系仍须独立 Reviewer 审查。

本文描述 P24-X10 工程稳定化的主线与代码职责，并保留后续 API 实验能力的契约。当前离线验收范围包含联合设计评审和实验结果循环契约；实施状态及验收结果见 Feature Registry，历史 run 的行为由其冻结 runtime 定义。

## 控制与状态

P24-X13 的辅助服务 `jev_passage_selector` 不增加第四个研究角色，只消费 `literature.passage.rank` 已绑定的来源。新配置和模型授权使用 v2；`decisions.py` 定义原生契约，`decision_transport.py` 复用调用日志、网络写入 Gate、恢复及价格账本，`passage_decisions.py` 冻结并归约完整候选池。`edara.agent-model-request/v3` 保存 `state/questions`；`edara.decisions-context-capsule/v1` 保存全部候选批次、来源状态、输入输出及费用上界，不使用记忆检索菜单。

自由选段评估每篇全部合法段落，最多选择六段；六段以内不调用模型，显式完整章节保留全部内容。评分只是相关性判断，排序、合法 ID、完整覆盖及数量由代码确定。独立 `edara.passage-decision/v1` 绑定调用、收据、评分和原有 PassageSelection，选择与调用消费原子提交。原文及未选段落保留，缺批或失败不能提交成功选择。

P24-X14 的 `edara.api-analysis-plan/v2` 不允许模型提供 expected。oracle 按冻结参数、分析单位、比较和缺失规则检查支持能力，固定代码生成权威期望值；实现与代码审查只见计划及案例输入。Subject 采集前必须通过准入，缺口保留为 `analysis_capability_unavailable`。配置 v2 的采集 Skill 拒绝旧版分析计划，防止缺少结构化定义的 v1 计划绕过准入；旧配置的同版运行与旧制品读取不变。新参考能力经验证后只能用于新源码的新 run。

USD campaign v2 用一个不可重置的价格账本覆盖研究角色、辅助判断与 Subject。局部比较 scope 上限属于同一总额；旧 CNY campaign 和 Subject 独立账本仍按其原契约处理。

P24-X15 允许显式授权后为同一 USD campaign 追加一个供应商价格。`campaign_pricing.py` 保存原账本快照和带哈希的变更记录，只追加端点、模型或明确返回别名，不改变总额度、scope、原费率或历史调用。更新前要求处理在途 reservation；提交中断仅能复用完全相同的变更记录。新 Reviewer 配置可绑定 AutoDL 的 `GLM-5.3-flash`、端点与 `AUTODL_API_KEY`；模型名保留供应商大小写，能力和端点标识仍遵守原格式。新配置用于新 run，旧 run 不迁移。

统一入口是原始 topic。原文及用户参考 URL 按 edara.research-topic-input/v3 捕获；URL 是未核验线索，必须取得来源、原文片段和独立评审后才可进入 Evidence。

Policy 在当前固定状态下选择科研动作、材料和目的。Kernel 统一检查权限、预算、前置契约，执行 Skill 并记录结果。候选动作在一个选择周期内只生成一次；选择后才建立执行节点。Coordinator 负责绑定输入及根据实际结果形成后续候选，不代替 Policy 决定研究方向。

AgentStateStoreV2 是唯一权威，使用 SQLite、不可变内容存储、追加事件、历史版本、当前引用表与检查点。独立 ScienceProjectionStore、ContextProjectionStore 和每步同步已删除；状态、导出、审计与恢复不依赖镜像。恢复默认执行完整审计，包括领域验证；快速 status 只核对固定状态及读取的对象，明确报告 full_audit_not_run。内容落盘而未被提交引用的对象不是已提交产物。

记忆检索只引用角色可见且版本一致的材料。新 runtime 将切块、FTS5、关系映射及向量缓存存入一个可重建的本地 SQLite 索引，通过公开 changed_keys 接口增量同步，不再将派生 memory 或同步事件写入权威历史。向量按编码器身份、维数和文本 hash 复用；相同 StateRef 不重读正文。关系变更只读取变化的证据记录，完整审计仍检查原始来源及领域契约。

研究角色的聊天请求使用 context capsule v4，冻结实际 messages、原材料 ObjectRef、字段、片段位置、文本 hash、角色、StateRef，以及选中和省略片段；验证与历史查看不依赖索引。必需材料必须覆盖非空白正文，不能省略反证来满足预算。历史检索构建临时索引，不覆盖当前索引；显式重建在独立文件完成后原子替换派生数据库。增量同步仍扫描部分计划与索引元数据，完整审计和状态摘要成本仍随历史增长；这不代表整体性能验收已完成。

每次模型请求绑定原始响应。分析编码禁用通用研究记忆补充，避免第二份实现读到主实现或答案。所有完整实验设计和执行卡都必须携带 analysis_plan；联合评审前校验其分析单位、比较、缺失数据规则与关键量。活动 API analysis 还必须绑定固定 oracle registry；registry 从冻结观察值由参考实现生成 expected，模型输入和执行 manifest 去掉 expected，只保留 registry 标识和可审计的来源绑定。registry 缺失直接阻塞，不能回退到 proposer 或 Reviewer 的 known answer。

P24-X11 实现通用上下文管理，离线验证采用完整回归加定点修复补跑，具体结果与实现提交绑定见 Feature Registry；不代表真实模型验收。单次输入预算使用 min(request_input_token_bound, model_context_window - output_reserve - safety_margin)，并计入 system 与消息封装；6000 改为默认批次目标，实际批次目标不超过输入预算的四分之一。当前计数仍采用 UTF-8 字节与消息封装开销，不是真实 tokenizer 计数。重复长字符串可以通过可逆引用表压缩，审计还原后核对完整内容。

Skill 请求超限时追加 context_plans，冻结原请求、原始研究目标、来源快照、角色预算、执行和 StateRef；不提交失败执行，不消耗原 Skill 的输出失败次数，也不消费此前收到的科研响应。计划 schema 继续使用 `edara.agent-context-plan/v3`，字段形状不变；新计划的 `implementation` 升级为 `context-manager/v3`，历史 `context-manager/v2` 保留原验证及读取语义，不迁移旧 run。context_batches 随计划原子提交，记录字段路径、字符区间及原文 hash。Policy 从当前可执行路线中选择，批次完成且合并请求满足预算后，原执行继续。history/explain 展示批次、摘要、响应及原执行关联；历史视图只读取指定状态。

`context-manager/v3` 对支持的结构化列表优先提供 `context.split` 或 `context.continue_batch`，避免先摘要后重复抄写同一清单。`context_batch_target` 衡量所选可变工作列表的规范序列化字节数，不计固定提示、共享科学条件和契约说明；实际完整 capsule 仍须通过角色输入硬上限和能力输出容量检查。多项批次超过目标、硬上限或发生截断时继续拆分；单项超过目标但完整请求能容纳时可以执行，不能容纳则明确阻塞。没有列表记录的单项原调用截断仍使用既有最多三次 `context.output_compact`，以正确消费原调用；拆分后的子单项使用既有有界 `context.list_compact`。非法输出的修正请求若因保留已接受条目及反馈而超过硬上限，直接阻塞，不能通过再拆分丢失这些约束。

原子提取、证据声明提取、原子评审和证据关系评审使用冻结的来源块或评审身份清单。列表截断后可立即选择 context.split；只拆分未完成区间，context.continue_batch 和 context.list_compact 生成各自完整 JSON，不抢救截断 JSON 的局部条目。批次身份绑定父操作、来源状态、完整原请求、实现及工作项；成功批次响应保持 received，最终由原 Skill 以多份真实 receipt 归约，在科学提交事务中消费。非法或截断响应单独保留。逐项修复只能改所属批次，缺项、重复、错源及额度不符不能释放父任务。开放式提取的完成仅表示指定材料已经处理，不表示发现穷尽。

科研模型返回服务商明确标记的截断响应时，追加 output_truncated 上下文计划；原始响应与费用保留，不生成科学制品或原 Skill 的输出错误反馈。Policy 选择 context.output_compact 后，以新调用身份从原始输入重新生成紧凑完整结果，不拼接截断 JSON。每个原操作最多三次紧凑重生成；已收到的新响应在同版本恢复时复用。Proposal 与局部修订验证同时保留原科研输入绑定和实际请求消息，联合评审继续绑定完整的独立响应。

摘录仅处理部分长描述字段，受保护字段保持原文。独立角色对每个摘要片段检查限定条件、反证和适用边界；拒绝结果保留，不能释放原科研请求。该检查是模型判断，不是跨片段语义完整性的证明。证据提取按来源块容量分批；原子提取在总数量上限内分配各批额度，完整保留选中来源块及顺序，不能满足正额度时保留原请求交给管理。各批响应和费用分别保留，合并结果仍经过原制品验证。

Policy 材料目录超限时冻结完整决策视图，按材料分页，每页保留目标约束和合法动作；Policy 可选择本页材料或请求下一页。分页请求绑定来源视图与前一请求，最终决策原子消费全部导航响应，同版本恢复不重发已收到的页面。分页不宣称已评估未查看的材料。Policy 输出截断使用有界的完整重生成，不拼接截断 JSON。

Policy 材料目录对模型投影 `material_id`、`capability_id` 和说明；说明保留候选题名、查询、
阅读问题、选中章节和评审语义，使不同来源仍可区分。仅 `literature.atom.focus` 额外投影
`compatibility_group`，用于识别共享同一评审依赖集合的可组合材料；组标识不是可选材料 ID。
内部 `binding` 中的依赖节点与来源引用由 Kernel 持有。普通请求的 `ModelCallJournal` 在
`model_call_prepared` 同一事务中把完整 fixed view 提交到 `policy_catalogues`，验证器从
原始 `context_ref` 核对其绑定，供选择校验、审计和同版本恢复。
分页先冻结目录，后续页面请求复用已有目录。两类请求中的 `policy_view_ref` 均指向完整视图，恢复在固定
读取范围内还原 Kernel 绑定，分页选择只校验当页可见的目录项。两类请求使用同一投影，
模型输出必须逐字复制所选 Skill 的目录 ID，不能输出内部
`gap:`、`parsed:` 等来源引用。非法选择的反馈明确所选 Skill、错误 ID 和该 Skill 当前可用的
目录 ID，这些诊断通过既有反馈的错误文字携带，不新增反馈 schema；不自动把内部引用映射为选择。
计划、材料和合法动作未变时，三次 Policy 输出失败仍
进入 `policy_output_stagnation`，反馈文字和调用状态变化不重置次数。

摘要分片使用句子或段落边界；无法容纳的完整句子不按字符强切。摘要修正请求携带已持久化的摘录与覆盖复核反馈；反馈只用于修正，不改变原响应。某段连续三次未通过后，Policy 可执行 context.retain_source，确定性保留该段完整原文并继续其他批次，不新增模型请求。最终合并仍检查输入预算，不能用失败摘要替代原文。

摘要批次同时受生成角色和独立检查角色的输入预算约束。实际 topic 入口以结构化输入保存任务指令、topic 和 intent，仅 source_text 可进入有来源绑定的摘录流程。同一原文 hash、片段位置、额度、实现和模型配置下，可跨操作复用已提交且独立审查通过的摘要；复用记录指向原摘要，不建立新模型调用，也不重复计费。复用链不作为新的审查依据。

假设、方法和设计不按局部结果拼接。摘要读取上下文携带原始目标、字段与原文位置，独立检查限定条件、反证和边界后，由一次有界调用综合。联合设计评审必须声明检查原始目标及所有完整设计输入；未解决覆盖或跨批冲突必须形成评审问题，不能以局部通过替代整体通过。这是可追踪的模型评审，不是对科学正确性或任意遗漏的自动证明。

实验设计使用 `proposal.experiment.design` 和 `edara.experiment-plan/v1`。每次设计由
Policy 在 `exploratory` 与 `complete` 中选择，并将 `scope_reason`、`scope_state_ref_sha256`（决策来源
StateRef 的 hash）和 Policy view hash 一起绑定。`exploratory` 必须声明有限问题、当前不确定性、
最小成功标准和 `upgrade_conditions`；`complete` 必须覆盖变量、对照、重复/采样、分析、
停止规则和执行前提。两种范围都保留研究目标及假设/竞争假设、方法与指标、证据需求、
预期限制和失败处理。计划、执行卡、结果评审、研究循环及最终 CommitBatch 复制同一范围绑定；
旧的 `edara.minimum-experiment-plan/v1`、`/v2` 仅作兼容读取，不迁移历史 run。

上下文管理不提供删除研究目标的缩小范围动作，也不提供未实现的本地能力切换。单项材料或不可分割的决策核心过大、且没有符合契约的处理路线时，仍可能暂停为 context_management_blocked；保留原始目标和剩余工作。列表续批和整体覆盖检查已接通；两个大型题材已通过离线联合设计评审及冲突后的局部修订。真实运行仍须另行核对冻结配置、资源和共享预算，本轮不启动真实 run。

产物影响计算展开实际输入中的集合成员，并结合生产执行的计划依赖，区分内容相同但执行不同的产物。CLI 与修订归约共用 research_impact；已执行下游按记录输入传播，尚未执行的节点按计划依赖传播。此边界是记录的执行依赖，不是对任意科学关联的自动证明；新增反证仍需科学重审。history、diff、explain 固定在指定 StateRef，独立展示执行结果、当前适用性、科学结论与决策费用。

## 证据与 Proposal

检索、全文获取、解析、原子提取、独立原子评审、证据声明提取和关系评审保持细粒度 Skill。缺口是研究判断的输入，不要求所有 gap 清零才能设计实验。来源、原子和关系通过现有有效性检查后，Policy 可说明依据、缺口及范围，以有限证据进入 Proposal；不能把未核验线索提升为证据。

活动关系是 `edara.evidence-relation/v2`。候选选择按 need 独立执行，pair 身份是 `(target_atom_id, statement_sha256, requested_need)`；四项关系检查必须显式回显，accepted 需要全部通过，insufficient 只影响当前 pair。EvidenceCoverage 继续使用现有容器和 schema ID，但完成度按 `(atom_id, requested_need)` 计算。同一 statement 或 atom 的另一个 need 不会被全局消费或清空。v1 关系只由历史冻结 runtime 读取。

API analysis 的固定案例由 analysis plan 的 `external_validation_cases` 持有，expected 由 `oracle_registry_id` 指定的 harness 参考实现生成并记录 registry hash。模型 `known_cases` 只记录诊断；primary 和 independent 执行都必须先通过同一组 registry 案例，再执行真实 collection manifest。Paper claim 绑定正文段落以及 execution、quantity、unit 和值/范围，确定性检查验证这些引用仍落在当前冻结材料中；代码不能自动证明自然语言比较方向，仍由独立 Reviewer 负责。

W11 的 `edara.agent-run-summary/v1` 是现有 StateStore 的附加版本化记录，不是第二套调度器。它与 run-control、turn 和 execution 的 CommitBatch 同步写入，供 status、审计和恢复读取任务方向、等待条件、最近材料、候选动作、预算和进度分类；既有状态转移和重复语义错误暂停规则保持不变。

假设、方法、实验设计和冻结分析计划接受 Proposal-prefix 联合评审。每个争议最多消耗三组严格配对的 Reviewer→回应/修订回合；每次回应和对应 Reviewer 结果作为不可变 round 提交，预算从这些 round 递增，随后最多一次 `proposal_adjudicate` Policy 裁决。回合绑定用途、用户约束、争议 fingerprint 和 StateRef，改写问题或产物哈希不会重置预算。Issue 同时记录成立性、处置和当前用途影响，并保留位置、依据、影响与最小解决方式。`accept_limited` 只允许进入现有 `EXPERIMENT_DESIGN_CAPABILITY` 的探索设计节点，固定写入限制，不生成 Evidence 或科学有效结论；权限、来源、预算和状态完整性错误不能被裁决覆盖。新证据、真实错误、来源更正或用户目标变化产生新的 reopen fact 后，才可绑定受影响争议重开。旧评审及失败不改写。

重开证明来自裁决后新提交且仍 active 的来源/关系事实，或实际评审执行血缘中绑定的、晚于前次裁决的显式人工 revision request。事实按原文 hash、引用位置和关系标识去重，改变模型文字、receipt 或 Evidence 包装不产生新事实。已使用事实累计保留在历史裁决及其预算链起点中，后来失活或从最终视图移除也不清除已消费记录。新链各轮沿用同一经来源重建校验的 `reopen_fact_sha256`，第二、三轮保留严格 predecessor 和连续回合约束；本链裁决前的材料增减不重置预算，无新证明时保持耗尽。

任务级研究请求通过现有 Policy action 和 Kernel 路径提交，不建立第二套调度器。请求先形成内容寻址的 `research_request`，再绑定现有 `query.plan`、检索、筛选、全文和 Evidence Skill；Skill 输入只携带 request hash。子任务完成后只向父任务返回材料、候选、Evidence、不可用或恢复耗尽状态，不自动关闭科学缺口，也不自动重跑父研究。

Proposal 局部修订的输出校正会把完整候选、方法和实验计划按字段绑定；当模型只返回不完整的实验路由时，校正请求只保留缺失字段、变化字段及哈希，避免把原计划和无效响应重复发送而越过冻结输入窗口。原始响应仍完整保存在 StateStore，投影只作用于下一次模型请求。

完成检查只接受绑定当前证据图的 coverage；同图的多次检查按输入 StateRef 的提交序号选择最新记录。时间戳可能相同，内容 hash 也不表示执行顺序，二者不能用来选择最新评估。补证产生新图后，旧图 coverage 不能作为新设计的完成依据。

## API 采集

## P24-X12 文献检索与补证闭环

新 run 的 Literature Broker 使用 `arxiv`、`openalex`、`crossref` 和
`semantic_scholar` 的能力注册。发现、身份、引用、全文和 evidence 能力分别记录；
Crossref/Semantic Scholar 的 metadata 结果不能直接作为来源绑定证据。provider 具备
独立速率、Retry-After、退避、熔断、缓存和 provenance，429/503/timeout/auth 不会变成
“无相关论文”。局部主题索引使用 SQLite；过期缓存只在 live 失败后以
`cache_stale_fallback` 明确标记。 provider 返回的无效或不安全 PDF locator 会被丢弃，候选元数据仍保留，避免单个访问地址污染检索制品。
对已记录 `identity_unresolved` 且没有任何访问地址的候选，调度器保留首次失败事实并停止
无输入变化的重复全文提交；限流等可恢复失败和出现新地址的候选仍可重试。
同一查询连续三次得到等价的全 provider 不可用结果后，调度器按 provider 结果而不是请求哈希
熔断该查询，转向同一计划中的其他查询；不同的请求封装不会绕过这条上限。

Evidence query 与 statement proposer 只接收由完整 TechnicalAtom 集合确定性投影出的决策字段；
完整原件、来源哈希和审计信息仍绑定在 StateStore。模型调用前计算冻结输入上界，超限时记录可执行的
分片诊断，不提交部分 Evidence plan。
Literature screen 也只接收候选集合的确定性评审投影；完整检索收据和证据图继续保存在 StateStore，
避免补证后候选增多把 reviewer context 推过冻结输入窗口。

实验设计、原子拆解、关系审查、coverage 和联合评审都可以创建绑定 `EvidenceGap`
的 `LiteratureRetrievalRequest`。补充结果分为 `triage`、`identity`、`evidence` 和
`proxy`；只有 `evidence` 经过全文、解析、技术原子、原子复核、关系复核后才能生成
新的 coverage revision。旧 evidence graph 和 Reviewer 结论不可变，只有依赖该 gap
的下游节点重新计算。

新运行的关系审查使用 `edara.evidence-relation/v2`。候选配对与关系审查分离；每个 need
独立选择最多三个声明，pair 身份包含 atom、statement 和 `requested_need`，同一声明可进入
多个 need 的独立审查。v2 relation 的四项质量检查分别覆盖引用位置、命题、条件与机制、跨句跨段
完整性；accepted 必须全部通过且 relation 与 need 一致，insufficient 只归属于当前 pair。
coverage 使用关系中显式的 `requested_need` 计算 `(atom, need)` 完成度。历史 v1 制品不迁移或改写，
旧 run 继续使用其冻结 runtime；新链不生成或消费 v1 relation。
补证构图输入绑定当前 evidence query plan；合并 prior graph 时只保留当前 plan 仍包含的
`(atom_id, requested_need)` 对应历史 accepted relation，即使其 Evidence 因旧 focus 已
invalidated。该保留不会复活 Evidence；完整 accepted Gate 仍要求所有关系都有 active
Evidence。即使 coverage 完整，缺失的 active 关系全部有历史 invalidated Evidence 时也只能
进入 `accepted_with_open_questions`，Proposal 必须显式列出失活关系及限制；不存在对应历史记录时仍拒绝。

缺口状态区分 `inconclusive_provider`、`no_seed_found`、`no_relevant_candidate`、
`partial_fulltext_unavailable`、`plan_error` 和 `design_accepted_with_gap`。每轮查询、
放宽、一次引用扩展和 provider 重试均有上限；失败写入状态制品后继续允许降低结论权限的
设计，不无限等待。补证停滞按历史累计 accepted `(atom_id, relation)` pair 集合判断，而
不是按相邻 coverage、首个 gap 的 hash 或顺序判断；只有严格新增 pair 才把无进展计数重置为零；相同、
回退或仅 gap 顺序/hash 变化都算一次无进展。连续两次无净新增后，不再通过重解析同一来源
延长循环，而是停止补证候选并把未闭合关系作为 open questions 交给设计评审。

Provider capability 是 run-scoped 的发现输入：认证或权限失败立即 quarantine，查询规划
只使用当前健康子集；旧 query plan 保持不可变，但执行会跳过已 quarantine 的来源并写入
synthetic unavailable attempt。429、5xx 和 timeout 只触发 cooldown。发现和全文 route
分别维护 capability，不能因全文访问失败移除发现 provider。全部来源因认证或权限故障不可用
时，receipt 进入 `inconclusive_provider`，由设计流程保留未决问题，不伪装成无论文或科学拒绝。

执行计划明确题目、条件、重复、参与者、顺序和轮次。单体是单参与者；协议包括 independent、synchronous、sequential。同步讨论的同一轮只读固定上一轮历史；顺序讨论按声明顺序更新可见历史。共享首轮判断必须显式引用，不能通过相同输入的缓存隐式共享。不同重复保持独立。

每个请求在发送前持久保存身份与 prepared 记录，发送时变为 dispatched；收到服务商响应后先保存原始字节，再形成正文、模型身份、用量、费用及状态。固定请求和响应同时进入状态引用。恢复复用已保存响应；dispatched 且无响应的请求视为结果不明，停止自动重发。服务商确认截断后的新请求使用 v2 request 制品，记录原调用、实际新参数、角色授权上限、上下文窗口和调整原因；旧请求保持只读。

研究模型的显式未知调用恢复先执行纯预检：核对冻结 `model_call_recovery`、原请求与角色、调用状态、替代链次数以及原预算内的替代容量。缺少历史授权、额度不足或身份不符时，在写入 interruption、replacement、预算预留或 run-control 之前拒绝；命令不能补填旧配置的授权。已有替代调用按原记录幂等返回，不解除后来出现的其他暂停。通过预检后的替代沿用既有 journal 和冻结延迟，保留原不确定预留及失败证据，独立记录新调用及费用，不改变科学结论。

讨论消费模型正文。采集只检查响应覆盖、来源和状态，正式统计由分析完成；不在采集阶段使用 json_field、count 或 mean 生成正式统计。研究模型与被测模型各有明确端口和账本，调用、token、费用与网络消耗同时受 run 总预算约束。

## 分析与独立复算

分析计划随 Proposal 联合评审冻结，包含分析单位、指标、比较、不确定性、缺失数据规则，以及关键量的单位和比较容差。主实现由现有研究模型生成 Python，经独立代码检查和已知答案样例验证后执行。

结果或论文的科学拒绝可返回联合设计修订。若仅分析计划改变，且假设、方法及采集设计保持一致，新执行卡复用原拒绝记录所绑定的完整采集；原采集卡与原始响应不改写。分析、复算与结果评审使用重新评审后的计划重做。论文同时保留原采集卡与新执行卡，披露采集后的分析修订，不能称为预注册分析。

第二份实现只接收冻结计划与原始数据，不读主代码、主结果或主实现的已知答案。它同样经代码检查和已知答案验证，在相同冻结环境运行。复算覆盖支撑结论的主要指标、比较和不确定性端点；两份结果按冻结容差比较。不一致进入定位与修订，不平均、不择优。缺少数据不能用空值一致冒充通过。

唯一执行入口是 `analyze.py --input manifest.json --output result.json`。Harness 使用按 digest 固定的 Docker 镜像，断网、只读源码及输入、独立输出目录、有限资源；不提供自由 shell 或运行时安装。容器操作身份、退出状态、标准输出、错误和结果文件保留审计。

## 论文与完成

独立结果评审将 `scientifically_valid` 与 `outcome` 分开；`outcome` 只能是
`positive`、`negative` 或 `inconclusive`。有效结果仍由 Policy 选择补证、诊断/扩大实验、
Proposal 修订、论文、关闭或切换方向，任何一种结果都不能自动写论文或丢弃。`prepare_paper`
必须先通过统一的 `paper_ready` 检查：没有未解决的工程/证据阻塞，研究问题的结束状态明确，
不确定结果及其原因写入限制，并且 Proposal、实验、结果和限制均可由当前 StateRef 追溯。
科学完成要求数据、主分析、独立复算和结果评审一致通过；进程退出零不表示科学有效。

论文直接读取新分析链、方法、来源和结果评审，逐条绑定 claim 与来源。英文稿件经独立评审后由明确配置的 Tectonic 编译。交付 paper.tex、references.bib、claim-evidence.json 和 paper.pdf。纯写作修改只重建写作后缀；统计或设计问题返回对应科研修订。未接受稿件或编译失败不能标为完整交付。

有效结果提交后，任务级 Policy 读取结果有效性、正面/负面/不确定结论、限制、原执行卡和任务完成条件，并在现有菜单中显式选择补证、诊断实验、研究修订、论文、方向控制或结束报告。有效阴性结果可以直接结束，不自动改成阳性结论，也不强制进入论文。继续研究的 `edara.research-cycle/v1` 记录绑定父结果、具体目标和完成条件，与对应 turn 原子提交；同一结果不会被重复消费。新实验版本沿用既有 execution-card、collection、主/独立执行和请求身份契约，旧版本只读。`propose_finish` 仍只为已满足科学完成条件的任务建立 completion；`finish_exploration` 只形成任务级结果，不冒充科学完成。

## 主线契约

| 制品 | 当前唯一主线格式 |
| --- | --- |
| Runtime 配置 | edara.api-research-config/v1 |
| 被测端口目录 | edara.subject-api-catalog/v1，每个端口含 subject-api-runtime/v1 |
| Proposal Evidence | edara.proposal-evidence-view/v4 |
| 实验计划、执行卡 | `edara.experiment-plan/v1`、`edara.minimum-experiment-plan/v1` 和 `edara.minimum-experiment-plan/v2`（历史兼容）、`edara.diagnostic-execution-card/v2` |
| API 计划、请求、响应、集合 | edara.subject-api-experiment/v1、subject-request/v1、subject-response/v1、subject-collection/v1 |
| 分析链 | edara.api-analysis-{plan,implementation,code-review,input,execution,result,verification,review}/v1 |
| 论文链 | edara.paper-{materials,manuscript,review,export}/v1 |
| 完整研究完成记录 | edara.api-research-completion/v1 |
| 导出 | edara.api-research-export/v1 |
| W06 Proposal 评审制品 | edara.proposal-issue-ledger/v2、edara.proposal-review-budget/v2、edara.proposal-adjudication/v2 |

新 run 不支持跨源码续跑、多版本输入回退、旧 basis/experiment-input 导入或训练实验。旧 run 和原始材料保留，使用原冻结 runtime 审计，不在新代码内维持历史分支。

## 失败与预算

系统生成的参数和跨阶段契约必须在模型调用前校验。模型格式错误保存实际原响应及反馈；程序错误保存工程失败；科学拒绝保留 Reviewer 原判定。模型输出错误按具体操作、实现 hash 和规范化输入版本统计，累计三次后禁止相同操作继续调用；同输入成功执行结束该失败序列。输入超限与服务商确认的输出截断进入独立上下文管理，不消耗原科研操作的格式失败次数。研究问题、材料或实现变化重新计算身份，错误文字变化不重置计数。参数化选择在创建节点前检查，实际执行仍核对已绑定输入；其他合法科研动作继续可选。该检查读取执行历史，尚未做到与历史长度无关。预算耗尽、结果不明且无法恢复、无可行路线时暂停。接收真实响应和结算实际费用不因随后校验失败而丢弃。

只有明确的模型输出形状和候选内容校验可以产生模型纠错反馈；不以“本次执行已经调用过模型”判断错误归属。状态存储错误直接传播，程序校验失败保留 pending 执行与已收到响应，恢复归约时复用该响应。runtime 在存储仍可提交时，将异常类型与消息写入 run-control v2 的 engineering_failure 暂停记录；重启和历史查看保留诊断。存储自身不可写时不能声称暂停已持久化。容量修复只由 provider-confirmed output truncation 触发，并同时受 provider/角色授权、上下文窗口和任务预算限制，不改变实验条件。

证据提取在输出边界复用 EvidenceStatement 的正式文本校验：声明最长 1200 字符，单项限定条件最长 2048 字符，拒绝非法控制字符和字段结构。qualifiers 经既有格式归一化后仅消除完全相同的字符串，保留首次出现顺序；制品仍排序并严格拒绝重复值，不合并相似条件或大小写差异。来源片段绑定在模型字段校验之外执行，绑定故障仍属于工程错误。原始响应与费用不随归一化改写。

PDF 解析使用同一固定隔离 bootstrap 做 worker preflight 和真实子进程启动。解析失败的 evidence observation 绑定输入 PDF/fulltext index、parser fingerprint、配置和来源 StateRef；planner 不再把任意失败节点无条件展开为新 parse node。相同 fingerprint 只保留一次显式重试机会，新的 runtime/config/input 才产生新的可审计路线。部分成功沿成功子集继续，失败来源进入 evidence gap；全失败由 Policy 选择来源替换、缩小证据范围、修订 Proposal 或暂停。

冻结 list work 在第一次调用前检查 capability-specific 输出上界。超限时先提交二分 parent/child partition，再执行子批次；每个 child 继续引用完整原始字段和原 StateRef。这个预检只解决已知的必然截断，不改变上下文窗口、研究目标或证据字段。

PDF parse observations bind the source PDF, full-text index, parser fingerprint, parser configuration hash, and source StateRef through the execution record. The Policy router suppresses a retry when that identity is unchanged and preserves the failed observation for provenance.

P24-X15 的响应别名可通过 `amend_usd_response_alias` 显式追加：必须绑定准确端点、请求模型与返回模型，保留修改前账本及原因，不变更价格、预算或旧调用。原生消费与恢复仅接受该 run 冻结配置中的角色绑定和 `response_model_aliases`；共享账本后续增加别名不会扩大旧 run 的消费权限。AutoDL 请求保留 `GLM-5.3-flash`，其已观察到的返回名 `glm-5.3-flash` 需显式列入新配置；原始返回名始终保留，禁止自动转换大小写。
