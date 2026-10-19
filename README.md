# E-DARA-autoresearch

## P333-X41：沿现有 Gate 核验科研覆盖与贡献

显式新契约 `scientific_coverage_contract="edara.scientific-coverage/v1"` 在现有提取回执、六维材料覆盖、候选评估和十四项 rubrics 中绑定真实探索、具体模块、逐字段主张及知识增量。兼容历史搜索可只读精确复用；来源 accepted、主题归属、原子或关系数量都不能替代候选审查。新方法与有独立信息增量的机制研究都可接受，科学充分性仍由独立 Reviewer 判断。首轮201个不同节点分批通过，适用源码及补验见 [X41 记录](evaluation/manifests/p333-scientific-coverage-v1.json)。新契约通过兼容工程后继启用，旧冻结运行不追溯套用新规则。

## 当前授权：完全独立科研重跑

用户已另授生成$30，外评$0。新workspace、新campaign、无前驱、新A/B候选身份；只复用程序与原始用户输入，不继承旧科学成果、记忆、读集、checkpoint、解析缓存或账本。原论文重新解析，科研执行先检索，再进入阅读提取与独立评审。第60次首次发送前的旧反馈越界已保全为暂停现场；独立新建和该通用边界修复均在现有X43/Live入口实现，详见[计划](docs/plan.md)。

独立run已启动：新工作区、新campaign、无前驱，生成$30、外评$0。五篇原文已用Docling重新解析，当前已实际检索并补充1篇全文，正在阅读/补证。旧B和旧账本没有进入新run；真实科学进展按[最新运行记录](evaluation/manifests/p333-stage6-live-pilot-v1.json)核验，不能以来源或调用数量替代评审。

### 上次交付（历史）

## 当前状态：离线修复与新科研验证准备，尚未启动

第59次及监测保持暂停。本轮在X42补齐容量触发、摘要首次投递和共享实际投递校验，并在原X40加入默认关闭的X43材料模式：只激活原文、来源身份与精确解析，重新真实检索、提取、构链和独立评审；旧成果留在原run，后续同scope工程接续保留新成果。原subject、预算、纠错与unknown不刷新，不降低X41覆盖/贡献及原双候选Gate。只交付离线验证和零发送准备，真实启动另待明确指令，详见[计划](docs/plan.md)与[操作文档](docs/OPERATIONS.md)。

本轮已完成：最终源码`c20f22e…`的99项定向测试通过；较早354项保留原版绑定，历史失败与补验不隐藏。原子创建入口同时防止删scope和删计划绕过subject约束。[X43验收](evaluation/manifests/p333-materials-validation-v1.json)记录各版证据。第60次已重新零发送准备ready，无新run或launch intent，原预算和unknown不变，等待明确启动指令。

第54次已协作暂停保全，费用 $0.159190、无本轮未结算预留。两个合法记忆读取被旧单工具限制拒绝；一次工作摘要 JSON 非法；提取任务补齐首批漏读后新增引用，又碰到单轮补读上限。未读引用的拒绝正确，不把全运行覆盖目录算作当前任务读取。

P333-X36/X37/X38 分别补齐摘要反馈、Policy 串行只读批次，以及原任务内有实际阅读进展的反馈和动态义务固定。用户已授权工程修复验证后自主继续；第56次使用冻结 `e1edaf2`（运行指纹 `e5e3e45…fed4d`）及原配置和累计预算，不热改冻结环境。第51—55次原记录和预留保留，不自动外评，不通过新轮重置科学拒绝、未知请求或调用计数。

## P333-X35：自动处理已确认未发送的连接故障

用户已授权常规工程修复、离线验证和继续执行，不再每次等待确认。新冻结 run54 将启用有限连接重试，复用原 operation、LangGraph checkpoint 和累计账本；收到过响应及结果未知的请求不能因此重发。第51—53次仍暂停，原费用和未知预留保留，科学 Gate、累计预算与外评边界不变。[119项离线验收](evaluation/manifests/p333-confirmed-unsent-recovery-v1.json)已通过。

第53次历史停点：schema修复已通过真实Policy请求（HTTP200），形成extract决策并进入五篇原文读取。随后工作摘要在连接阶段发生 `ConnectError`，确认 `not_sent`、无新增预留，已按约定协作暂停。尚无候选评估或完整Proposal；第51/52次继续暂停，原费用和未知预留未动，没有自动恢复、外评或启动54。

P333-X34 修复该原生 schema 根类型，并在新请求发布和预留前检查同类错误，161项离线测试通过。旧52不能更换原请求或源码后重发；用户授权的单次后继53已使用同一累计预算及X33交接启动。旧冻结文件、费用和未知预留保留。离线与真实验证范围见 [修复验收记录](evaluation/manifests/p333-native-policy-schema-v1.json)。

P333-X33 为暂停的工程阻断分支增加显式交接模式，准备与创建使用同一资格检查。第52次使用冻结 `067ddd7` 启动，执行绑定已原子交接，旧任务、原响应和未确认费用仍属于第51次。114项离线验证与启动前准备见 [交接验收记录](evaluation/manifests/p333-paused-branch-handoff-v1.json)，本轮真实阻点见 [运行记录](evaluation/manifests/p333-stage6-live-pilot-v1.json)。

P333-X32 在现有 LangGraph 图/checkpoint、LangChain Agent/摘要 middleware 和调用账本上接入原生 `AsyncSqliteStore`。Policy 可检索、回读有来源的历史后决策；Science/Proposal worker 接入记忆和工作记录回读，Proposal 包另区分必读材料与可选历史，Science 原必读范围不变。必要原文、反证和未解决 finding 保持可验证。同一研究 workspace 内的跨课题记忆只提供线索，摘要不签发科学接受。新配置显式启用，旧包保持原行为；离线范围、原始失败及最终源码绑定见 [X32 验收记录](evaluation/manifests/p333-research-memory-v1.json)。

P333-X18 的离线实现与必要检查已完成；分批失败、补验和源码绑定见 [金额预算控制验收记录](evaluation/manifests/p333-budget-only-live-v1.json)。

P333-X31 的离线补验已覆盖三个 Policy 交接中断点，以及候选两次格式纠正失败后的 Reviewer 反馈、正式提交和恢复。后续非 JSON 纠正保留为失败 attempt，在原次数和预算内继续；原稿资格与科学 Gate 不变。精确消费、费用、预留及最终源码/JUnit 绑定见 [验收记录](evaluation/manifests/p333-bounded-format-repair-v1.json)。

P333-X30 已在开发树为 candidate check 增加无损包装：模型返回完整裸 `CandidateAssessment` 时，只补 `kind`/text/assessment 外壳，科学字段不变；不完整对象仍拒绝。29 项 Proposal 输出契约测试通过，见 [验收记录](evaluation/manifests/p333-candidate-assessment-envelope-v1.json)。

P333-X29 已 **retired**：它曾移除 candidate check 的 `review_submission_feedback`，但该字段是候选 Reviewer 自身的纠正反馈/原稿绑定；review-loop 审计失败后已恢复。只有 acquisition_outcomes 作者工作记录仍可投影，见 [X29 记录](evaluation/manifests/p333-candidate-feedback-projection-v1.json)。

P333-X28 统一 review/candidate check 的模型包投影与正式提交校验，存储 package 不变，候选自身纠正反馈保留。离线集成已从合法非空 acquisition 历史走到候选检查和正式 assessment 提交，核对原包、材料读集及恢复；来源作者说明仍从原包派生。范围与证据见 [验收记录](evaluation/manifests/p333-review-context-projection-v1.json)。

P333-X27 已在开发树为 summary 工作历史加容量边界：最多 700k bytes 的最新完整消息，旧历史用 omitted 元数据表示，checkpoint tool receipts、科学上下文和普通消息不变。第 44 次 acquire summary 的 1.38MB 超限是直接证据；14 项测试通过，见 [验收记录](evaluation/manifests/p333-summary-history-bound-v1.json)。

P333-X26 已在开发树为 candidate check 做上下文投影：模型可见 package 排除 acquisition_outcomes 作者工作记录，保留候选、证据、条件、反证、rubrics 和全部存储内容，其他 worker 不变。第 42 次两个 check 上下文离线重建由 611k/724k 降到 376k/489k；32 项定向加 41 项 fake 全链路（去重后 70 个不同节点）通过，见 [验收记录](evaluation/manifests/p333-candidate-check-context-projection-v1.json)。当前余额不足以启动新 attempt。

P333-X25 已在开发树修正候选修订范围：`revise_candidate` 错指另一个候选时，worker 获得一次精确原候选 ID 反馈，第二次才 `revision_scope`；同时把科学 blockers 与 `unbound_source`/`revision_scope` 归为 `scientific_rejection`，不再误报 indeterminate。第 39 次仍保留三项科学 design findings；41 项相关测试通过，见 [验收记录](evaluation/manifests/p333-candidate-revision-scientific-classification-v1.json)。

P333-X24 已在开发树为 acquire/extract worker 增加一次精确未读来源反馈：screening 引用未读 span/未授权 source 或遗漏 required span 时，worker 收到具体 ID 并要求 read_span 后重交；第二次仍缺才失败，来源 Gate 不变。第 39 次已真实跑过 extract 阶段并形成 31 个科学制品、候选和挑战，说明 X24 解除了第 38 次的无进展循环；候选仍被三项独立设计 finding 阻断，尚无完整 Proposal。30 项相关测试见 [验收记录](evaluation/manifests/p333-science-source-read-feedback-v1.json)。

P333-X23 已在开发树把 review 任务拆成容量有界批次：单个 review task 默认最多处理 4 个独立 not_reviewed 对象，其余对象保持 pending，不裁剪正文/required spans/counterevidence，也不降低逐对象审查 Gate。第 37 次因 13 个对象的完整输入无正输出额度停止；36 项相关测试通过，见 [验收记录](evaluation/manifests/p333-review-batch-capacity-v1.json)。该批次仍需新冻结 attempt 验证。

P333-X22 已在开发树修复 full review 重提的格式纠正继承：`review_shape` 的独立重提拥有自己的一个格式纠正，原任务机会不刷新，`correction_of`/中间 ancestor 仍阻断；内容保持 Gate 不变。第 36 次因此类 `format_repair_exhausted` 停止，47 项相关测试通过，见 [验收记录](evaluation/manifests/p333-review-resubmission-format-repair-v1.json)。该修复仍需新冻结 attempt 验证。这里的“一次”是 per-task 历史上限；对象级重复自修复不再视为永久终止，按新的有界 repair attempt 处理（见 AGENTS.md 契约演进）。

P333-X21 已在开发树实现 settled 工程暂停的显式前驱交接：`prepare` 与 `bind` 使用同一只读资格证明，格式/结构工程失败可在旧 run 保持 paused、原响应/费用/审查不变的前提下交给新 attempt；科学拒绝、unknown、未结算、pending task 和 active owner 不获得交接，截断仍走原强证明。第 35 次已通过只读资格检查；55 个不同测试节点通过，见 [验收记录](evaluation/manifests/p333-settled-engineering-predecessor-v1.json)。第 36 次仍需新的冻结环境和零发送检查，本轮尚未启动真实模型调用。

P333-X20 已在开发树实现 Policy 结构错误的同范围反馈：完整 JSON 但结构不合法的 Policy 输出获得一次有界重提，进展只认同一 action 内严格结构缩小；跨非法动作/格式修复的纠正链沿实际绑定查找基线，断链/循环/身份冲突拒绝。补验还覆盖 `not_sent` 纠正的显式恢复：新调用只重发未发送的纠正，原已收到响应不重发，恢复提交决策后再次恢复零发送。去重后 97 个不同测试节点通过，分批失败与补验见 [验收记录](evaluation/manifests/p333-policy-shape-feedback-v1.json)。本轮没有真实模型调用，第 35 次仍暂停在冻结源码 `f725d23`；该实现不能直接恢复原 run，真实效果需新冻结 attempt。

第 35 次已因 Policy 格式修复的内容保持校验阻断而协作暂停：7 条 accepted 来源审查、1 条 insufficient，尚无候选或完整 Proposal；本轮费用 $0.427117。原稿多余的 target_ids 被纠正稿删除，其余字段相同，但校验未放行。监测与自动接续均暂停；不恢复第 35 次，第 36 次必须重新冻结、准备并检查后再启动。版本、费用和证据见 [当前计划](docs/plan.md) 与 [真实运行记录](evaluation/manifests/p333-stage6-live-pilot-v1.json)。P333-X19 离线验收保持通过，真实候选反馈效果本轮尚未验证。下述为此前历史。

当前工作已推进到第 33 次：7 条正式来源审查、2 个候选、尚无正式候选评估或完整 Proposal，运行等待一次显式恢复。P333-X17 已完成评审输入／诊断和单轮分类的离线交付，未新增付费调用；分批测试及修正记录见 [验收证据](evaluation/manifests/p333-candidate-review-classification-v1.json)。新分类区分当前阻断、完整成功、未结束和证据不足；测试与真实效果分别验收。当前计划见 [后续工作](docs/plan.md)，下述第 31 次数据保留为历史记录。

## 当前实施：plan333 真实验证与阶段 7、8 工程交接

P333-X13 已将仅文字／缺结构字段的来源审查接入现有 Policy 完整重提：绑定唯一原稿、失败格式稿、完整原对象与来源，继承原任务剩余模型／工具／资金及已用格式机会。Reviewer 自己重提完整判断，程序不从叙述填入科学结论。前65个不同定向节点最终通过，失败及补验保留。第31次重提的直接容量阻断已修复：原回读复用唯一正文和邻接ID表示，完整保留引用、质量标记、原读取顺序及邻居正文；本次34项受影响检查和保存输入零发送预览通过。用户最新要求收尾交接，暂停新增真实 run，不启自动接续。

P333-X12 已完成来源视图和补证链的定向工程修复：保留原解析及来源门槛；Policy 明确缺口和方式，执行者逐缺口回报；完整读集使用可逆共享编码，冻结任务包还原后继续逐字段验证；实质采用已映射新来源的对象可进入独立审核。原响应、旧失败和累计费用保留。

实现 `0ff84ad` 与直接阻断修复 `e8fa1e8` 的增量检查最终通过120个不同节点，失败及补验保留，不是一次无失败全量回归。详见 [来源与补证链工程记录](evaluation/manifests/p333-evidence-work-engineering-v1.json)。工程检查不表示真实 Proposal 已过审。

P333-X11 已实现可解析审查的提交纠正、单候选直接返工、逐问题再审和停止准入。第29次冻结版本暴露的 text-only 原稿缺口由 P333-X13 补齐，旧29仍保持原终态。纯格式纠正不能新增科学判定字段，此边界保持。工程闭环检查不代表真实 Proposal 已完成。

第31次历史执行：首次来源审查触发5项必要 uncertain 引用违规，Policy 已派发同15对象、同GLM、继承63次剩余模型额度的完整重提；首请求在发送前因重复上下文超出保守字节边界而阻断。原稿已准备、没有送达重提Reviewer；0正式来源结论，无候选／Proposal，外评0/6。第31次唯一终态一致性与零新增调用重放通过。本次费用 $0.466534，累计 $8.927519，旧未知预留 $0.055155，无新未知。详见 [真实试跑记录](evaluation/manifests/p333-stage6-live-pilot-v1.json)。第31次及旧run不重开，新修复尚未真实运行；不启自动接续、不 push／merge。

`P333-X10` 将旧最大容量策略接入全部 live 模型入口：完整请求形成后，联合端点、上下文和累计预算选最大输出，并绑定费用预留与超时。`P333-X10-W1` 按用户明确授权为AutoDL缺失规格采用GLM官网依据，显式区别于端点实测。第24次保持原暂停及截断响应；第31次历史运行已停止，第33次仍等待恢复。源码改变才更新冻结安装，普通状态查询不重装；未来获准的新尝试仍核对当时配置、服务和累计余额。操作见 [容量说明](docs/OPERATIONS.md#p333-x10完整请求后的统一最大容量)。

`P333-X7` 的冻结 `9d07fa4` 已完成本轮工程验收，支持运行前提供多篇原始 PDF，复用真实 Docling、来源位置与实际读集；逐来源筛选、独立材料覆盖审查，以及综合形成后按缺口补证。已解析不代表已读或已审查，论文篇数不直接证明材料充分。`diagnose` 只读展示材料、候选／方案版本、审查、费用和评价分母。冻结验收见 [阶段 7 工程记录](evaluation/manifests/p333-stage7-engineering-v1.json)，其后筛选输出契约修复另做定向验证；具体入口见 [操作说明](docs/OPERATIONS.md#plan333-阶段-7用户论文运行预览与只读诊断)。

`P333-X8` 已完成工程验收，核对框架接管的图执行、checkpoint 与 Agent 工具循环，以及保留的科研、预算、来源和副作用边界。冻结 `26dd697` 的第 16 次终态完成一次一致性检查与零新增调用重放，旧未知预留保持不变，详见 [阶段 8 工程记录](evaluation/manifests/p333-stage8-engineering-v1.json)。真实入口目前止于 Proposal／外评；Study 和报告仍为固定 profile，报告模型为 fake，通用真实实验和报告生成尚未开放。

`P333-X6` 已完成报告工程验收：逐主张和数值绑定、独立报告审查、Markdown/PDF、精确依赖闭包和幂等交付。冻结安装的 Proposal、阴性结果、结果知情分析、研究停止四类报告均完成，11 页 PDF 已实际编译并检查；首次文件写入失败及显式恢复保留。源码与覆盖范围见 [阶段 6 工程记录](evaluation/manifests/p333-stage6-engineering-v1.json)。科研模型为 fake，不证明真实研究质量。

`P333-X6-W1` 是独立的真实 Proposal 开发诊断：真实文献和模型、扩展检索、共享 24/6/30 USD 预算，实验保持 `not_run`。其冻结环境与工程开发隔离；失败、未知预留、实际费用和产物单独记在 [试跑记录](evaluation/manifests/p333-stage6-live-pilot-v1.json)，不因工程验收通过而宣称真实方案或外评完成。

本轮继续使用五篇启发论文、DeepSeek生成／Policy／摘要与独立GLM Reviewer，沿用共享账本。第24次的截断和工程暂停仍保留；第31次费用仅代表当时状态，当前累计费用需查共享账本。完整真实Proposal仍未完成。

当前 CLI 使用新的 `edara.framework-workspace/v6`。核心与实验依赖仍分别由 `requirements/framework-stage0.lock`、`requirements/framework-experiments.lock` 锁定；原 v1—v5 工作区只由各自冻结环境读取和恢复，不自动迁移。准备好显式离线编译环境后，可运行：

```powershell
edara-framework workspace-init --workspace ../framework-data/workspace-v6 --campaign reports --limit-microusd 100000
edara-framework demo --workspace ../framework-data/workspace-v6 --campaign reports --profile report_proposal
edara-framework export --workspace ../framework-data/workspace-v6 --run-id <run-id> --output ../framework-data/deliveries --compiler-environment ../framework-data/resources/compiler-environment.json
edara-framework verify-delivery --directory ../framework-data/deliveries/<delivery-id>
```

报告、真实配置预检、暂停与恢复入口见 [操作说明](docs/OPERATIONS.md#plan333-阶段-6真实-proposal-准备与隔离运行实施中)。以下为阶段 5 的冻结历史，示例格式与当时版本对应。

## plan333 阶段 5（冻结历史，工程验收完成）

`P333-X5` 已完成工程验收：受审 Method／Plan 可落实为冻结的执行与分析规格、代码、资源和实验承诺，经真实本地 Docker CPU 或本机 HTTP 夹具执行，再由独立复算与结果审查驱动修订。最终干净安装的 8 个 profiles、预算场景及零新增调用恢复通过。科研模型仍为正式调用接口上的确定性 fake；HTTP 夹具不连接真实模型 Subject，实际付费为零。失败批次、补验和精确源码见 [阶段 5 工程记录](evaluation/manifests/p333-stage5-engineering-v1.json)。

阶段 5 的冻结 `edara-framework` 使用 `edara.framework-workspace/v5` 工作区。旧 v1—v4 工作区与冻结源码保留，不自动迁移或跨版本续跑。原 Proposal 的 `not_run` 是交付当时的历史事实；后续执行、分析和结果审查记录在新的 `StudyManifest`。退出成功、数据有效、复算一致和科学支持是四件不同的事；有效负结果可以通过结果审查。

使用 Python 3.12。核心依赖按 `requirements/framework-stage0.lock` 安装；Docker 实验额外安装 `requirements/framework-experiments.lock`，该锁约束已有依赖版本不变。分发包提供 `[framework,experiments]` 可选依赖；核心安装不自动准备 Docker 镜像。环境准备、运行与查看示例见 [阶段 5 操作说明](docs/OPERATIONS.md#plan333-阶段-5实验资源运行与恢复)。

```powershell
python -m pip install --require-hashes -r requirements/framework-stage0.lock
python -m pip install --require-hashes -r requirements/framework-experiments.lock
python -m pip install --no-deps --no-build-isolation -e .
edara-framework workspace-init --workspace ../framework-data/workspace-v5 --campaign study --limit-microusd 100000
edara-framework resource-check --workspace ../framework-data/workspace-v5 --environment ../framework-data/resources/cpu-environment.json
edara-framework demo --workspace ../framework-data/workspace-v5 --campaign study --profile study_supported
edara-framework inspect --workspace ../framework-data/workspace-v5 --run-id <run-id> --kind study
```

上述 `resource-check` 需要已显式准备的环境回执；缺镜像不会在实验中自动拉取或安装。代码和输入只读挂载，评价真值只供独立评价器读取。历史阶段 5 曾按谱系限制技术修复和科学修订次数；这些是当时的历史 admission，不是永久禁令。现行应按有界 repair attempt、科学修订和独立 Review 处理，并保留原结果与费用。目录职责见 [架构](docs/ARCHITECTURE.md#plan333-阶段-5执行分析与结果回溯)，验收范围见 [评价说明](evaluation/README.md#plan333-阶段-5真实执行与结果反馈验收)。

## plan333 阶段 4（冻结历史）

阶段 4 已完成离线工程验收，接通候选比较、Method／Plan 和科学回溯。两个独立设计任务依据同一问题和证据提出候选，独立 Reviewer 检查来源条件及有向组合，由主 Policy 保存选择。选中版本展开研究方案，终审逐项覆盖十四项 Rubrics；候选最多一次针对性修订，Method／Plan 最多一次联动返修。这些是历史阶段 admission，不能作为阻止后续有界修复/修订的理由；新的重试与修订仍必须遵守科学 Gate、预算和独立 Review。

Proposal 的 `accepted`、`open_issues` 和 `review_incomplete` 分开保存，实验始终为 `not_run`。全部科研模型仍为确定性 fake；工程检查不能证明真实科学质量。完整框架回归 307 项通过、2 项失败；修复后 21 项补验通过，最终干净 wheel 的 10 个场景及零新增调用恢复通过。分批记录见 [阶段 4 工程验收](evaluation/manifests/p333-stage4-engineering-v1.json)。

新入口 `edara-framework` 在显式的 v4 工作区运行。真实 LangGraph、LangChain `create_agent` 与 SQLite checkpoint 管理独立 Policy、worker 和 Reviewer。文献 profile 提供检索、原文回读、原子与证据关系、逐项独立审查、缺口补证及工作摘要；两个 worker 继续先完成先处理。

远端检索、Jev 和科研模型全部为确定性 fake／协议夹具，共享 campaign 预算和账户限流，`actual_paid_cost_microusd=0`。真实本地 PDF 使用独立锁定的 Docling 环境，保存完整文本、OCR 来源、表格和位置。工程验收、真实解析与科学质量分别报告；真实模型和真实实验尚未接入。阶段 2 的持久 fake 实验继续可用。

安装使用 Python 3.12 与阶段 0 精确哈希锁：`python -m pip install --require-hashes -r requirements/framework-stage0.lock`，随后 `python -m pip install --no-deps --no-build-isolation -e .`。发布包提供 `[framework]` 可选依赖组。

```powershell
edara-framework workspace-init --workspace ../framework-data/workspace-v4 --campaign demo --limit-microusd 10000
edara-framework demo --workspace ../framework-data/workspace-v4 --campaign demo --profile proposal_second_candidate
edara-framework status --workspace ../framework-data/workspace-v4 --run-id <run-id>
edara-framework inspect --workspace ../framework-data/workspace-v4 --run-id <run-id> --kind proposal
edara-framework resume --workspace ../framework-data/workspace-v4 --run-id <run-id>
```

使用仓库外的新工作区，不读取旧凭据、`.env`、配置或历史 run。旧格式使用对应冻结源码，不自动迁移。目录与职责见 [架构](docs/ARCHITECTURE.md#plan333-阶段-4候选方案与依赖回溯)，Docling 准备、本地 PDF 导入与恢复见 [运行说明](docs/OPERATIONS.md#plan333-阶段-4方案运行与检查)，验收边界见 [评价说明](evaluation/README.md#plan333-阶段-4候选方案与回溯验收)。

## 迁移基线：旧系统能力

以下内容保留旧系统背景，只适用于各自记录的源码版本；旧 CLI、历史测试和付费配置不能作为新框架的验收或授权。

E-DARA 是可回溯的科研 Agent，从原始 topic 进入文献、技术原子、证据关系、Proposal、实验设计、API 采集、分析和独立结果评审。Policy 选择动作与材料，Kernel 检查权限、预算及契约，Coordinator 绑定输入并处理结果。

系统保留三个研究角色。Jev 通过 OpenRouter Decisions 辅助固定来源的段落相关性评分；科学接受、完成状态和预算仍由原研究流程及代码控制。原始材料、未选段落、响应和失败记录继续保留，StateStore 是唯一权威，检索索引可以重建。

来源不足时可以带着明确的开放问题进入设计评审；支持、反证、条件和限制都须保留。采集前检查分析参考实现的支持能力；主分析与独立复算隔离，结果接受独立 Review。正面、阴性和不确定结果均可推进研究，论文不是强制终点。代码存在、离线通过、真实流程完成和科学有效性分别报告。

P24-X26/X27 正在补齐通用研究反馈、版本化 Proposal 草稿、共享预算依据与 Jev 检查点旁路评价。系统规则不绑定某个 topic；实验内容由研究流程提出并审查。当前实施边界与尚待真实验证的工作见 [总计划](docs/plan.md#p24-x26通用研究反馈闭环)。

P24-X29—X31 增加经独立审查的步骤依赖输入、有界分批整体 Review，以及显式可信本机审计缓存。完整权威材料和历史调用继续保存；输入容量或覆盖不足时明确阻塞，历史工作策略另有累计次数限制。新的分批审查协议尚不能凭工程测试宣称与全文单请求科学审查等效；契约和验收边界见 [架构](docs/ARCHITECTURE.md) 与 [评价说明](evaluation/README.md)。

P24-X32 增加显式 `budget_and_progress` 开发策略：新设计与分批 Review 按共享预算和可核验进展推进，取消原三次生成／十二次额外调用停止线。相同义务上的无进展重复会保存诊断并暂停，正式 repair 继承成功材料、失败和费用。P24-X33 的分析能力及完整离线执行链仍在实施；真实研究完成须单独验收。

`condition_aware_proposal` 提供显式研究方案交付：从受审原子和关系综合问题，生成两个候选，独立检查条件与反证后选择，只有胜出者展开方法和实验计划。方案审查与科学实验完成分开记录。当前实施与首例开发评测见 [plan222](plan222.md)；机制和评测通过不等于已证明质量收益。

## 恢复

新任务可显式启用 `resource_discovery` v1，自主选择公开 GitHub/Hugging Face 数据，并从官方 PyPI 解析完整 binary wheel 依赖。独立 `resource-preparation` 工程目标复用原生 Policy、Kernel、StateStore 和六阶段准备链，无需 Subject 或 PDF 解析资源。首次获取计算实际 SHA-256，固定容器决定 wheel tags，安装离线执行。配置、预算与失败边界见 [操作说明](docs/OPERATIONS.md#p222-x5自主资源发现)。准备通过不代表科研结论有效。

普通 `research resume` 在原目录复用已完成成果和保存的响应，默认不全历史审计、不复制 run。源码或消费者修复记录为新的消费来源，旧请求仍按保存的输入、契约和权限处理；未知发送不自动重发，已收到响应的费用按原 reservation 幂等结算。完整历史检查使用独立的 `research audit`。确需独立分支或回到较早阶段时，仍可显式使用 checkpoint restore／repair；具体边界见 [操作说明](docs/OPERATIONS.md#暂停与恢复)。

P24-X18/P24-X19 支持网络恢复及设计讨论暂停：可恢复的发送前连接故障自动等待最多 600 秒；恢复策略 v2 在授权内最多两次同输入研究调用替代，延迟 5、30 秒，v1 保留显式恢复。旧 run 在暂停状态显式追加授权，原配置与累计费用不改写；Subject 未知调用不自动重采样。

resume --until design_ready 将运行停在当前受审执行卡就绪处，继续采集须有绑定该卡和 StateRef 的 stage release。检查点只为同一仍有效且当前 oracle 支持的设计继承放行，否则保留停止条件、清除旧放行；新分支始终 paused。原 JEV run、原账本和自动跟进继续保持停止；2026-10-10 获准的 P222-X6 使用独立 campaign，从原 topic 新建任务，最多执行一轮正式 Subject 采集。工程验证及真实停点分别记录在 [评价说明](evaluation/README.md)。配置、存储和 Skill 契约仍须兼容。不支持任意旧实验导入、训练实验或存储 Schema 迁移；具体状态、命令与拒绝条件见 [操作说明](docs/OPERATIONS.md#暂停与恢复)。

检查点覆盖解析、原子评审、陈述提取完成、关系图构建完成、证据就绪、设计就绪和完整采集；检查点 restore 本身不自动发起模型调用。

## 安装与运行

需要 Python 3.10 或以上，分发名为 `e-dara-autoresearch`，Python 包名为 `edara`。

~~~powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e . -r requirements-dev.txt
~~~

基础安装不含模型和 PDF 解析资源；可选依赖为 `agent-memory` 和 `pdf`。分析需要预先准备、按 digest 冻结的 Docker 镜像；论文 PDF 使用显式配置的 Tectonic。Windows 的运行与资源放在 D 盘仓库外；使用 PDF 解析器的任务运行目录需要 ASCII 路径，独立资源准备目标没有该解析器限制。

将 [研究配置模板](configs/exploratory-experiment.json) 复制到仓库外，填写模型与被测端口、环境变量名、资源、已核实费率、预算和分析镜像。模板不能直接用于付费运行。

~~~powershell
edara-agent preflight --config <config.json>
edara-agent research run --topic <topic.md> --config <config.json> --run-dir <new-run>
edara-agent research status --run-dir <run>
edara-agent research pause --run-dir <run> --reason <reason>
edara-agent research resume --run-dir <run>
~~~

topic 中的 URL 和 `--reference URL` 只是未核验线索。发现支持 arXiv、OpenAlex、Crossref 和 Semantic Scholar；限流、全文失败和没有相关候选分别记录。已保存响应按日志复用，未知调用按其有效恢复授权处理，原响应、预留和替代费用保留。

准备能力通过 `research preparation enable-preview/enable-apply` 对单个暂停 run 显式启用；`research resources` 分开管理声明、验证和许可，`research requests` 接收资源缺口答复。原生 Policy 可安排程序生成、独立审查、固定 Docker 环境执行与产物验收，再交接下游。首版依赖使用包含传递依赖的固定哈希 wheel 集合；缺失环境形成请求，不在宿主机任意安装。准备通过不替代科学 Review 或采集许可，历史 run 不自动获得新能力。具体操作见 [操作说明](docs/OPERATIONS.md)。

新任务可显式冻结多文件准备工作区 v2：完整源码快照、固定环境版本、原始日志，以及最多两次代码修订后的独立审查和执行验收。Policy 原文回读也须显式启用。两项均保留旧任务契约；当前 Judge 仅用于离线对照，不自动修改在线 Policy 输入。验收分别记录原生 fake 流程和真实模型／Docker 组件，尚不证明通用科研任务有效性。

新任务可显式启用 `prepared_subject_data` v1 和 `research_cycle` v2：程序将准备回执及来源行绑定到 Subject v4 与概率 registry v2，支持明确成员集合的多 Agent 聚合，区分实际二元标签和来源支持的生成概率。首次发送前冻结采集身份；结果 Review 后保存 Policy 下一步决定并原子暂停，普通恢复不能执行第二轮。此能力的工程检查与真实运行状态分别记录在 [评价说明](evaluation/README.md)。此前联合 fake 通过；入口路由现已修复，并补齐资源作者的冻结科研与数据契约输入。历史真实终态、失败和费用保留；新尝试完成资源准备及科学修订后，在正式采集前因完整段预算不足暂停，零 Subject，M4 尚未完成。

`research status --run-dir <run> --watch` 提供每 5 秒检查、变化时刷新的终端状态视图，显示实际进程观测、准备依赖、用户请求和费用；目前不提供独立 Web 工作台。

## 科学讨论与双 topic

科学初评发现问题后，作者可以请求定位、举证反驳、要求上游修订或声明缺少资源。正式往返绑定材料、字段与账本；同一争议最多三轮有效科学交流，无新增内容时提前交独立裁决。早期裁决只开放准备准入，最终仍由覆盖完整材料的唯一整体 Review 决定。JSON 语法错误使用带解析文档哈希和行列位置的确定性反馈，不消耗科学讨论轮次，也不自动修改模型答案。

`research batch start/resume/status/pause --manifest <batch.json>` 可同时管理最多两个 topic。每个 run 独立 campaign、额度、进程和运行目录；共享账户队列默认全局最多两个模型请求、每个 run 一个，重型本地准备默认串行。两个 run 均停在 `design_ready`，不自动放行 Subject。清单格式、源码冻结和恢复要求见 [操作说明](docs/OPERATIONS.md#双-topic-批量运行)。

## 文档与验证

| 文档 | 职责 |
|---|---|
| [架构](docs/ARCHITECTURE.md) | 模块职责、科学 Gate、制品和恢复契约 |
| [操作](docs/OPERATIONS.md) | 配置、启动、暂停、恢复、审计与排障 |
| [长期计划](docs/plan.md) | 当前顺序、研究目标与后续路线 |
| [评价与验收](evaluation/README.md) | 验证方法、证据与历史结果 |
| [贡献流程](CONTRIBUTING.md)、[代理规则](AGENTS.md) | 开发、文档和交付要求 |

所有 pytest 通过 `python tools/test_runner.py run -- ...` 执行。功能状态以 [Feature Registry](evaluation/manifests/feature-registry-v1.json) 及其绑定证据为准。历史验收不替代当前验证；许可证为 MIT，第三方来源见 `THIRD_PARTY_NOTICES`。
