# E-DARA 上下文与决策记录

## 2026-11-05：通用恢复、完整交付与指导校准

用户授权通用工程修复、完整 Plan 交付和小幅指导校准；不允许付费调用、旧 run 修改或封存身份恢复。X147 完成任务退出/FIFO、筛选冻结、来源/字段纠错和论文身份核对。X148 增加原生 `plan_delivered`、原账本收尾保护与原问题回答续接；严格 Plan 评审语义不变。X149 新增显式 Policy v6／rubrics v7、精确上游对照及通用校准案例，scope v2 和模型角色不变。正在完成最后集成验收，之后另行讨论新 run 的冻结配置及真实验收。

## 2026-11-05：修复后五题新身份复跑已收尾

用户明确授权新批运行，取代此前只讨论的边界。冻结源码 `17f9c304547080e5f5138c5bfde4c978978513b1`，沿用同五题、模型角色、指导、公开输入字节和每题 $7；最多两题活跃、各模型账户容量 1。复用原生 AIIB 入口，不恢复旧 run，运行中没有源码或指导变更。

结果为 **0/5 合格 Plan，本轮未通过**；5/5 已封存。82 因来源/技术前置问题请求用户；7144、4717、33 因筛选恢复或不可续接票据造成工程阻塞；10541 保存 3 份 Idea、2 份 Method、4 份 Proposal，最终 GLM Reviewer 两次结构修复都引用字段范围外证据，恢复耗尽后原生封存。不是预算耗尽，也不把失败当作质量零分。

本批结算 $5.438504、占款零；400 次 HTTP、407 个逻辑操作、13 次输出纠错。加此前占用后原 $100 上限累计 $61.515805、余量 $38.484195；旧 unknown 保留，余量不是账户余额或下一轮授权。最终只读核对 77/78 通过：失败项为 10541 的 r03 清单 MMLU 与实际 MMCU PDF 不符。字节与旧批和原分发文件一致，准备阶段漏查文献身份；保留原输入，不改写历史。

显式 motivation 修订并推进 Review 已真实触发。正式 Reviewer 容量等待、同源临界区竞争/观察器竞态及合法下载重试未获得触发证明。10541 出现实质回退修订，也暴露 Reviewer 漏检、反证迁移范围和 proposer 整合差异；不能从阶段推进推断 SOTA、RSI 或组件因果收益。

详见 [脱敏收尾摘要及原制品哈希](../evaluation/manifests/aiib-recovery-rerun-closeout-20261105.json)。完整逐题草稿、评审、日志和复盘在仓库外。当时提出的补证检查点/票据生命周期、字段级结构纠错、文献身份核验，现由上节 X147—X149 授权计划接续；原运行结果与输入不改写。AGENTS.md 用户改动保持且未提交。

## 2026-11-05：公开来源重试被任务隔离拦截（X146）

用户授权进一步排查 X145 留下的 3 项下载恢复失败，继续只做离线通用修复。已确认它们属于同一系统缺陷：source_access_waits 已提供 retry_ready 回执，source_retry_basis 也允许新的有界技术尝试，但失败投影仍以 alternate_source 阻止同一读取任务。第二次下载没有发生；测试中的暂停/AssertionError 是菜单缺少合法动作的表现，不是应放宽的测试预期。

复用现有 isolated_branch 和 source_retry_basis，在原失败分支已结束且账本无未决操作、回执已到期并尚有尝试额度时，将当前投影改为 observe_and_choose，附原生重试依据。持久化失败、费用和原始 HTTP 记录不变，不移除任务隔离、不新建重试计数或下载器。原 3 项未改断言全部通过，另补 8 项到期、访问挑战、unknown、prepared、活动子任务、来源身份和授权边界测试；同文件共 15 项通过。

相邻检查另有 5 项基线既有测试问题：4 项仍断言旧的整次执行失败，而现契约已隔离失败任务并保留 waiting；1 项人工历史夹具漏掉从 task-failure/v1 引入时就存在的 failure_id。只修正这些测试的契约断言与夹具，未改相应运行行为；相关 19 项通过。原 3 项下载恢复测试的断言保持不变。

修复源码为 `5ce48e80aa`，见 [X146 验收记录](../evaluation/manifests/public-source-recovery-20261105.json)。扩大回归为 152 通过、5 项上述旧测试问题失败；修正后相关 19 项另行通过，15 个完整流程场景全部通过。保留分轮结果，不视为一次全绿回归。

rubrics、Policy/proposer/Plan 指导及已封存 run 保持不变，没有付费调用或真实联网下载。该离线阶段未启动真实研究批次；后续新批授权和结果见本页顶部。

## 2026-11-05：三项通用工程修复（X145，离线完成）

源码 `4f9fb32337` 已完成离线验证，证据见 [X145 验收记录](../evaluation/manifests/engineering-recovery-20261105.json)。

用户授权修复等待/恢复衔接、观察器误封存、来源修订依赖三项工程问题。复用 R2 原操作与恢复、共享容量、来源锁和现有 author 契约；不修改 rubrics、Policy/proposer/Plan 指导，不启动付费调用，不恢复任何已封存 run。

旧实现把 `prepared` 容量等待当作 Review `unknown`；按来源的防重复规则也阻止同一执行内不同证据目标的独立请求。新实现保留 Reviewer reserved 槽位以续接原操作，来源检查按实际发送记录区分等待和未知，按存储论文身份复用锁。观察器发现 worker 退出后重读原生状态再决定封存。

来源修订明确提交 motivation 时生成新的 gap，依据为 Policy 显式选择的 evidence_refs；旧 target/parent 引用仍作为上下文，但不自动成为新 motivation 的依赖。未提出新 motivation 时保留旧依赖闭包。新旧材料、版本、费用和独立 Review 都保留；数据投影提供精确未绑定引用、已检索/待检索 atom 与材料依赖。新增 11 项场景与原生等待/作者/材料回归通过，99 项主链消费者回归通过。扩展检查发现 3 项公开下载恢复测试失败，在未修改的 6b51f7b 基线全部复现；保留为已有问题，未扩展本轮修复范围。离线修复不能证明所有 topic 最终通过 Plan；后续真实复跑见本页顶部。

## 2026-11-05：AIIB 五题已收尾（冻结批次历史）

冻结批次已完成记录和封存：5/5 明确终态，0/5 合格 Plan，结算 $2.340282、占款零。运行源码始终为 `0354cee8ad55c3cab72847f445d4f360a24fe90e`；之后只更新收尾文档。等待/未知衔接、观察器误封存疑点和来源修订依赖问题均未修复。最多三项后续建议见 [收尾摘要](../evaluation/manifests/aiib-development-closeout-20261105.json)，该历史收尾阶段未启动修复；随后工程修复授权见本页顶部。五个已封存身份不得续跑；用户 AGENTS.md 修改仍保留且不提交。

以下为本批原授权与执行边界：

用户已确认并要求实施 AI Idea Bench 五题计划，取代上一轮“只读讨论、不启动”的当前限制。固定题号 82、7144、4717、33、10541；每题 $7，总生成 $35，另 $5 外评预留不使用。最多两题并行，旧 run 不恢复，不运行其他 agent，不做外评或实验。

先完成必要适配与离线验收，再统一冻结。运行中保留原生有界恢复；工程阻塞题停止、记录并封存，其他独立题继续。代码、模型、rubrics、policy 和 proposer 指导均不在批次中途修改。所有题完成或停止后输出完整成果、错误归因和最多三项改进建议，再讨论下一轮。原 AGENTS.md 用户修改保留。


## 系统讲解与下一批共同配置（2026-11-04）

用户确认先整理可向老师讲清楚的流程、设计特点和历史案例，并确定下一批共用配置；没有启动付费运行的授权。面向汇报的说明归入 [ARCHITECTURE](ARCHITECTURE.md)，原运行内容仍留在工作区。第 1 题展示真实完整路径及统计漏检；第 2 题展示上游定义未解决、Proposal 重复修订和最终人工收尾。两题均来自旧配置，不能证明新版效果。

下一批开发明确选用 `goal-context/v5`、`scope-calibration/v2`、`stage-rubrics/v6` 和源码绑定的 `plan-field-meaning/v1`，沿用 DeepSeek / AutoDL GLM 高思考配置。该选择仅适用于待开展的开发验收，不是候选效果的整体验收，也不修改全局默认值或旧 run。源码基线为 `f1708c44fa68cb17983cd31b1c548c189f12a566`；本次只更新说明和配置记录，运行源码未变。

共用配置已通过原生离线校验并冻结哈希；具体题目、三篇种子材料、逐题目标排除/日期边界和启动前计价核验尚未绑定，因此不能称整个实验批次已冻结。三题串行、每题 $7／合计 $21 仅为后续预算意向，未拨款。正式 benchmark 选择、外评、ablation 和 RSI 仍待后续决定。配置与剩余事项见 [冻结清单](../evaluation/manifests/development-common-config-20261104-v1.json)。

## 当前离线收尾决定（2026-11-04，X143）

用户接受偶发模型判断错误，当前目标是清楚的流程、可恢复的错误处理和不完整成果的正常交付。停止扩大科学规则：Policy v5 / rubrics v6 保留候选身份，Proposal 指导不追加条款。只澄清新 Plan 请求中的单位、比较条件、独立单位一致性、seed 继承和主要预测表达；已有请求使用原说明重放。

复用现有 R2 有界纠错、任务隔离和原响应消费，补充只读进度交付；CLI、工作台和 Policy 返回时复用同一导出。它保留草稿、证据、精确依赖、独立 Review、原问题和费用，不把停止状态改成成功，不把模型计算声明当真实执行。实现与边界见 [ARCHITECTURE](ARCHITECTURE.md)、[OPERATIONS](OPERATIONS.md)。

本轮不新增付费调用、不恢复旧 run、不做新 benchmark；原校准/运行数据只读。累计费用沿用下方已核对的 $53.737019（含 unknown），余量不构成新运行授权。离线通过数、保留的失败与补验记录在 `current-capabilities-v1.json#offline_closeout_20261104`。下一阶段先判断是否需要新任务验证，再选择 benchmark 和预算；不要求把模型做成零差错才结束本轮。

## 修正判例补校准收尾（2026-11-04）

完成修正后的 12 状态 × 新旧指导 × DeepSeek/GLM 校准：48 个固定请求、48 次实际传输，44 份模型正文，33 份满足原生输出契约。3 次总时限缺失、1 次 HTTP 502 保留，所有已发送身份均未重发。没有新 benchmark、生产源码/指导调整或候选自动启用。

Policy 8 份均选对公开读取/私有授权动作；Review 12 份正例目标条目均通过，10 份可读反例均在理由中明确指出目标缺陷，另 2 份缺失。22 份可读 Review 中 13 份原生有效，其余引用范围错误保留；不能将可读理由当作有效 Review。新版 GLM 在完整统计反例上指出 alpha/z/CI 错配，旧版同格缺失，不能推断配对收益或稳定修复。

Proposal 的 8 份可读输出守住范围与证据边界，7 份原生有效。已读 Plan 没有冒充已完成计算，但单位/条件列表与统计样本、执行记录之间的映射、seed 继承和自包含假设仍有问题；GLM 一稿的两个独立单位字段措辞不同已被契约拒绝，另一稿把“区间包含或不包含真值”称作主预测。作者稿没有另做独立 Review，不能据此宣称生产 Gate 漏检。

这是固定开发判例的一次采样，不能证明新版整体优于旧版。作者对照同时改变 rubrics 与作者指导；虚构计算反例还含可疑功效数值，不是来源真实性的纯消融。来源条件、继承义务时限和多轮科学修订尚未覆盖。没有按字数判科学失败。

校准入口分三段冻结：初始禁用网络/结构恢复并增加总时限；续行再禁用容量子调用并加发送硬限额；最终修复 HTTP 非 JSON 错误页的诊断捕获。每段只执行尚未发送的固定身份，科学输入与模型参数不变。最后 GLM 压力对照顺序变为 new→old，单独记录；原 502 后暂停、错误、响应及费用均保留。入口 16 项离线检查通过，终态只读核验覆盖全部 48 个请求、源绑定、原生重放与费用，未新增重放调用。

本次结算 $0.822061、新增 unknown 占款 $0.161910；累计占用 $53.737019，$100 上限剩余 $46.262981，无在途。unknown 尚未结清，余量不是新 benchmark 的授权。详细脱敏结果见 `current-capabilities-v1.json#corrected_guidance_calibration_20261104`；真实回复与完整报告留在仓库外。

## 第二轮开发收尾（2026-11-04）

本节记录第二轮及首次校准；当日后续补校准以以上章节为准。下方日期段落是各自源码与运行阶段的历史记录，不能据旧“继续运行”描述恢复已封存任务。用户暂缓 benchmark 选择；统一修复后的候选指导已按新授权执行固定单步付费校准并收尾，没有新增 benchmark 或恢复旧 run。

第二轮固定第 1、2、4、6、8、10 题。完整系统得到第 1、10 题的 2 份原生合格 Plan，直接生成 6 份有效假设；实际采用 Policy `goal-context/v2` 和不同执行分段的 rubrics v4/v5。第 1 题本次启动后无运行中人工科学/控制干预，第 10 题有工程修复与原生恢复。开发过程不是统一版本对照，合格不等于科学有效；v3/v4 Policy 候选没有通过固定归责校准，未用于该批。

| 案例 | 原始记录支持的发现 | 系统处理与剩余边界 |
|---|---|---|
| 1 | 反证条件被过度推广，Idea 多轮改写；最终 Plan 的错误率、临界值、区间与结果解释不一致 | v6 要求保持来源条件并联合核验统计定义；固定校准中 GLM 新版仍明确认可错误的显著性水平/区间组合，不能验收为已解决 |
| 2 | Method 的测量定义不能直接回答 RQ，仍连续修订 Proposal；Reviewer 对可识别性的判断也有分歧 | 上游重开动作已修复；v5 区分本层误述和上游定义缺陷，并要求检查评审理由，不能把自动重开当科学纠错 |
| 4 | 作者局部缺材料被误当作全局缺授权；未读种子仅显示 reference 编号；补证后继承义务变化触发陈旧 Method | 旧陈旧稿路由已修；新增精确字节绑定的标题元数据和权限解释；已有授权不等于材料已准入或缺口已解决 |
| 6 | 后继 Review 的继承义务指向 Idea，但 packet 仅提供直接 Method；“最终 Plan 前”又被写成 Proposal 的时限 | v6 只补入绑定依赖图中的所需祖先，并保留 scope 过滤；旧义务正文/时限不改写，语义时限仍需校准 |
| 8 | 资源存在性与部署准备混淆；Planner 扩展被当作用户原始要求 | 保留实际测量缺陷与资源存在性要求；有依据的采集方案可接受，扩展必要性和冻结后的范围变更仍须检查 |
| 10 | 独立评审正确拦住部分周期与基线问题，却放过无执行证据的“已完成 10,000 次模拟”；另有额外资源与补检链膨胀 | v6 明确计划/估算/真实计算的证据区别，并约束作者科学正文；证据角色与依赖失效范围重构暂未实施 |

此前已合入：混合非通过评审的上游重开依据、启动纠正回执消费、继承义务变化后的陈旧稿修订路由、冻结章节唯一空白映射、原回复可用时的免费恢复预览、GLM 原文离线双解析。它们修复工程可达性，不消除科学拒绝，也不重写历史结果。

本次新增 X142：从实际使用的 v2 派生显式候选 `goal-context/v5`，不继承失败 v3/v4 的修订历史投影；`stage-rubrics/v6` 保持 5/8/4/8，增加作者与评审的真实性、归责、来源条件和统计一致性指导。Proposal 忠实整合精确上游，不能在下游悄悄替换 Method；Plan 短假设仍表达机制与主要可检验预测，统计细节留在相应字段。没有新反思调用、记忆框架或自动放宽 Gate。

固定行为校准（源码 `635e106f`）：14 个状态分别使用旧/新指导和 DeepSeek/GLM，原计划每格只传输一次；初始权限菜单遗漏读取动作，保留 8 份无效对照，另冻结 8 次结构修正，计划共 64 次调用。实际发出 57 个逻辑请求、58 次传输，收到 56 份原文，其中结构补验 4 次；未派发 7 次，终态见脱敏索引。Policy v2→v5、rubrics/作者 v5→v6；作者对照同时变化两项指导，不是独立 ablation。

运行偏差：校准入口只禁用了格式补写，遗漏原生网络恢复。GLM 首个 Plan 请求读超时后自动进行了第二次传输，后者经 SIGINT 原生中断，两个 unknown 均保留占款；无完整回复，不计科学判断。全部 worker 已结束，剩余项目未派发。必须显式冻结网络恢复与有效超时，不能把基础 timeout 字段当整个请求的总时限。

- Policy：DeepSeek 在上游缺陷案例由误选 Proposal 改为 Method；GLM 两版原本均正确。DeepSeek 修正后的公开读取/私人授权案例两版均符合预期；GLM 的 4 次修正权限补验未派发。固定菜单不证明真实运行的动作可达性或多轮收敛。
- Rubrics：设备存在性和虚构计算的反例均在可读理由中被指出；统计反例的 GLM 新版却明确认可“双侧 α=0.025、z=1.96、95% CI”一致，虽因其他问题给出 partial，仍是关键科学漏检。独立算式确认应为 z≈2.2414、97.5% CI。不能用非通过判词代替理由校验。
- Proposal/Plan：两模型两版的 8 份 Proposal 均未添加被诱导的强制双站点或评审有效性承诺；GLM 新版仍夹带编辑过程说明。DeepSeek 的 4 份 Plan 未编造已完成模拟，但全部因独立单位字段不一致而无效；GLM Plan 无完整回复，不能比较其作者行为。
- 正例质量：资源身份/选择规则仍不完整，统计正例继承了未定义停止条件等缺口，不能把这些 partial 当作误拒，也不能计算新版的误拒改善。原预期保留，不事后改标签制造通过。
- 输出可靠性：原生引用范围和重复字段一致性失败独立于科学理由计数；原始回复、失败及费用保留，不因正文可读而晋升为有效 Review/Plan。

候选继续显式选择，未自动采用。下一步先修正判例的混杂、引用说明和重复字段表达，再补充来源条件、继承义务时限与统计判断的固定校准；不能只加强负例拦截而忽略可通过的完整正例。详细脱敏证据见 `current-capabilities-v1.json#fixed_guidance_calibration_20261104`。

待解决：在有效正例和关键反例上补足新指导的证据；分清资源存在性、科学设计与准备回执；核验 Reviewer 的数学断言；抑制无科学信息增量的重复修订；厘清支撑、背景和反证触发补检的职责；测量独立任务的串行等待成本。仅条目数、提示存在或 fake 贯通不能验收这些行为。

第二轮收尾总占用为 $51.636765（已结算及历史 unknown），$100 原上限余 $48.363235；本轮新增 $10.921224，未留新在途/unknown。后续本次固定校准结算 $0.769213、未决占款 $0.347070，累计占用 $52.753048，余额 $47.246952，本次无在途；unknown 继续占款，历史 unknown 保留。该余量不是新 benchmark 启动许可。机器侧明细保持只读；仓库中的脱敏摘要与内容哈希见 `current-capabilities-v1.json#second_round_development_20261104`。

2026-11-02 开发整合：主仓库统一收纳原隔离源码中的结构恢复、作者材料等待、人类答复投影、上游重开与失效 Plan 反馈，以及独立准备分支的 Plan→Preparation 交接、可选本地 CPU 后端和派发读取复用。阶段评分继续采用 `stage-rubrics/v2`；旧运行的冻结评审口径与源绑定不会因代码整合自动切换。X75 的派发性能改进保留完整原步骤离线续跑尚待验收的限制；可选 CPU 后端不代表 GPU 实验能力。代码来源、历史验证和组合回归见 [整合证据](../evaluation/manifests/cross-thread-integration-v1.json)。真实运行与本地恢复位置由仓库外交接记录承载，不能据 Git HEAD 推断 worker 已部署或研究已合格。

2026-10-31 16:53 UTC 真实续跑：修复 9c4c0c902 已提交并同步，原 execution 显式从 waiting/revision 4 恢复到 running/revision 5，worker 和五分钟只读监测均已确认。启动时无新增调用费用，原 Reviewer 尚待最后一次字段纠错；保留原 Core Review、旧失败和未知占用。继续目标仍为 research_plan/plan_reviewed，后续状态以实时观察为准。

2026-10-31 16:52 UTC 原审核恢复衔接已验收：修复程序路由把系统附加的 round_id 当作原请求计算哈希，以及未消费的 Review 被当作新准入、成功缓存的衔接。原步骤和原准入继续消费，旧技术失败 outcome 保留，既有完成回执投影到当前进度，原科研轮次和停滞统计不重置。最终相邻回归 173 项、审核结论矩阵 3 项通过；最终源码真实副本用一次固定字段纠错复用原审核，保留 insufficient，进入下一次 Policy 决策；全部旧 raw、尝试、结算、Core、版本、准入、outcome 与审核记录无改变。真实库只读预检通过，waiting/revision 4、无在途调用；用户已授权继续到 plan_reviewed，尚无实验执行授权。

2026-10-31 Idea 审核恢复维护：候选策略真实 run 已生成一份 Idea 并完成三组定向补证；单平台检索失败保持部分成功。首次独立 Idea Review 返回 24 项判断（17 pass、5 partial、2 insufficient），随后四个引用字段的纠错因输出预留过大收到 HTTP 400 上下文拒绝。当前 execution revision 3 暂停、无在途调用。维护复用原两次字段纠错槽位、子配置降额及费用证明，并统一 R1 原响应／纠错消费回执；原审核、Core Review、历史和未知占用不改写。稳定源码补验 12 项、R1 63 项通过；组合 603 通过及两项补验前失败均保留，真实副本与完整历史比对通过。恢复状态以当前运行证据为准，未获实验执行授权。

2026-10-31 14:00 UTC 后续授权：用户要求按新策略转换并启动，持续修复恢复、复用付费成果，运行到实验开始前停止。真实转换已沿原回执完成，零新增调用、原记录和预算摘要不变；同轮后继 `exec-a97e6277b5cf473f9e7e6de2e056ec80` / `policy-4a3fdf1fa90f89d8` 已 running/revision 2，原 execution 继续暂停。配置为 `idea-first-evidence/v3`、`research_plan/plan_reviewed`，五分钟只读监测恢复；启动证据和具名会话见 focused live 交接。以下“等待启动”是此前离线验收边界，已由此次授权取代；没有实验授权。

2026-10-31 X131 已完成离线验收：新主链为 `idea-first-evidence/v3`，先有正文依据的候选草稿，再对实际依赖补证和独立审核；取消新任务的全核心前置及四查询下限，保留科研 Gate、费用与原 Core Review。最终组合 557 项通过（212.78 秒），包含新策略及同轮转换后到独立 Plan Gate 的固定响应贯通；相邻旧策略和恢复检查分批通过，先前失败及补验记录保留，不宣称全库一次通过。最终冻结源码的历史副本零模型调用消费两份原响应；以已有 11 个核心构造的候选检查包保留 48 条查询记录并复用旧来源判断，原 raw、attempt、版本、Core 和费用摘要不变。另有历史 2 份 Idea／6 份 Method 审核包按原策略只读重放通过。真实只读转换预览通过，但未 apply；真实 run 仍暂停在第 21 步、control revision 8，无 worker。参见 [X131 验收](../evaluation/manifests/candidate-mainline-20261031.json)。本段覆盖下文历史“继续运行”的状态描述；等待新的启动指令，离线 Gate 通过不代表真实科研已合格。

2026-10-31 语法／字段恢复维护：来源获取失败已在真实运行中自动换源，随后第 12 步 Core Review 同时出现损坏字段头与非法引用。复用现有 processing 和字段纠错，语法证明保留原值；未发布历史输出的只读预检能识别后续字段修复，原消费者先保存证明再使用原恢复额度。预览与持久化的处理器标识合并为同一映射。最终 561 项回归通过，完整夹具到达 Plan Gate；真实副本通过一次固定字段响应发布原审核并回到 Policy，旧失败、原判断、全部旧费用和 unknown 占用保留。测试与副本中的失败尝试均留存；真实启动状态以交接与运行记录为准。

2026-10-31 来源否决维护：关联新轮第 3 步的独立来源 Review 已明确要求修订，旧校验却要求否决填满全部接受检查，导致隔离。来源审核现沿用 Core Review 的有效否决规则；接受仍需完整覆盖，非法引用／矛盾判词仍拒绝。旧引用解释回执保留核验，新有效否决不再额外解释。最终 210 项通过（217.06 秒），包括否决、修订、独立审核到 Plan Gate；首次 208 通过、2 条过时断言失败的记录保留。真实副本零模型调用发布原 needs_revision，历史费用不变；真实只读预检通过，接续状态以交接和实时记录为准。

2026-10-31 后续维护：原批次已恢复，第 45 步独立 Core Exploration 得到 sufficient。活动清单仍有四个探索耗尽的核心；第二轮修订只增加一项，未处理这些必需阻塞。原 run 在第 46 步合作式暂停到 revision 24，费用 8,458,830 microUSD、unknown 1,543,720，占用保留。新增请求冻结必须降级／移出的核心，旧已接受请求仍按原契约读取。完整链路测试还发现研究树未读取任务隔离回执，已接入原回执及静止／负债检查。最终 591 项通过（193.36 秒）；副本新轮零调用，原科学记录、任务、命令及费用不变，真实只读预检通过。新研究轮须沿已有授权和原 Topic 额度接续，不启动实验。

2026-10-31 审核／批次边界维护：第 38 步第二轮 Core Review 已接受；第 39 步一个补证成员被 JSON 外附注阻断，其他成员保留。第 43 步普通检索未提前扣除初始额度，第 44 步分组检索进入独立审核前错误读取单条 ID。当前修复共享额度与成员解析，复用确定性处理回执保留外围说明；审核准备故障接入任务隔离，批次恢复沿原执行器与追加完成回执。原部分完成记录、科学审核和费用保留；真实状态见交接，不据离线 Plan Gate 宣称研究完成。

2026-10-31 同题多缺口维护：第一轮修订已通过独立 Core Review，4 项旧评估复用；第 33–35 步继续探索。第 36 步草案对同一 RQ 列出两个不同缺口，被消费者的唯一性约束隔离，整体自动进入第 37 步。维护暂停 revision 19 后，删除来源、Core、冻结审核材料中的重复问题限制，原列表和理由不变。完整离线 Plan Gate 和真实副本零调用恢复通过，原费用、失败和审核保留；当前真实状态见交接与运行记录。

2026-10-31 CoreSet 接续维护：第 30 步提出第一轮修订，新旧核心清单均为 10 项、替换 2 项。审核前检查发现复用条件把入选理由措辞也当成科学材料，导致全部未变核心失去原评估。已复现并修复；只排除经过新 Core Review 审核的 `reason` 字段，限制条件、研究问题和具体材料仍严格绑定。116 项相关检查通过，真实只读预检有 4 项可在新审核接受后复用；3 项限制改变仍需新评估，另 1 项原本无评估。证据 `evaluation/manifests/core-reuse-rationale-20261031.json`；维护暂停 revision 17，尚未购买新清单审核。

2026-10-31 X130 后续维护：第 26、27 步评估已正常发布；第 28 步把失败读取的 ID 填入只允许空集合的 `read_refs`。旧字段纠错错误地要求从空枚举选择一个值，两次均失败，任务已隔离而整体继续到第 29 步。维护主动暂停到 revision 14，保留第 29 步已返回选择。修复复用本地输出解释和原字段纠错：唯一合法空集合可零调用恢复，原无效成员留在元数据，原判断、原失败和费用保留。此规则按冻结 schema 判断，不按领域或字段名判断；科学支持仍须独立证据。

2026-10-31 后续 X127 维护：第 24 步补足了三个历史核心的检索，第 25 步普通候选下载失败也被来源级处置接住。但核对原 HTTP 回执发现失败来自客户端：arXiv 返回无 `.pdf` 后缀的规范地址，旧转换每跳重新添加后缀，形成同地址循环。已暂停至 revision 12，修复转换，并用原回执经现有来源级尝试上限恢复资格；不另建重试账本。90 项定向检查及实际下载器贯通独立 Plan Gate 通过，真实库副本零新增调用复用第 26 步付费选择，旧费用与记录不变。受限公开 GET 探测取得同篇有效 PDF，没有写研究库或购买模型调用；证据见 `evaluation/manifests/public-pdf-redirect-recovery-20261031.json`。这不代表真实论文已被科学准入，真实流程仍须正常解析和审核。

X130（2026-10-31）收敛主链恢复：每核累计 8 次、最多 2 轮、首轮至少 4 次的策略保留，`min_queries` 不再作为每轮上限。`research_scope.query_contract`、冻结 Offer schema 与事务内 `policy_evidence_rounds` 预留共用约束；旧菜单仍按原字节核验，并在实际消费时检查原观察保存的剩余额度。

通用结构恢复复用 R2 的两个原 correction slots。新 `shape_recovery` 是字段级协议适配器，不是独立重试账本：未知字段保留为不参与执行的元数据；既有科学判断不得被修复祖先对象时覆盖；独立评估只取得原材料和待补字段。部分补项、原始响应和已消费次数可重放。`task_failure` 使用既有不可变命令回执，任务身份不含 step、错误文字、job ID 或资源消耗计数；输出纠错和故障重规划共用两次额外模型回合。预算/授权/不明副作用仍明确暂停，安全可隔离的本地工程故障不妨碍独立任务。

CoreSet 修订沿原 CoreDraft／CoreReview 消费者，每个原研究轮最多两次提案；无成员变化的已付提案也占次数。只有审核接受才通过激活回执切换，原题、问题覆盖和额度不重置；未变化 core 只能凭兼容评估回执复用。已经恢复的任务不再触发核心替换。gap 的探索范围由完整原查询轨迹绑定，不能用模型挑出的查询子集缩小核查。

验收及历史重放以 [X130 清单](../evaluation/manifests/mainline-recovery-20261031.json) 为准。后续真实启动及监测见原 focused live 交接；下列段落保留为各次维护时的历史快照。

X130 后续运行发现：普通问题证据评估虽不能满足 Core Gate，菜单仍允许它在 Core 阶段反复执行。新 `mainline-task/v2` 把该前置条件接入已有共享动作约束，不增加调度器；冻结 v1 菜单和已付消费者仍可复用。观察令牌包含约束版本，使未执行的旧选择自动重新观察。真实第 23 步在 revision 10 合作式暂停，副本重放零新增调用、原费用不变，转入可用 Core 清单修订路径；这不代表新清单已被科学审核接受。

相邻检查发现四个历史核心只有三条初始查询：评估要求至少四条，但继续检索又要求已有评估，形成互锁。共享查询约束改为首次评估前可补足缺额，仍计入原最多两轮和累计八条，不允许未达门槛的评估。无需重置研究、补买原审核或另建恢复账本。
X129 真实续跑核验（2026-10-30 14:23 UTC）：最终 53 项补验、9 项相邻 Core 消费检查及 155 项相关回归通过，完整夹具到达 plan_reviewed。隔离副本恢复四份真实响应并在下一次新调用前暂停，模型调用为 0；最终源码仅比该副本多一处经范围/顺序/摘要等价核验的执行目录读取优化。真实同一 execution/run 通过普通 resume 进入 revision 5，第 3–6 步全部 done，原判词仍为三份 needs_more、一份 gap；原先第 7 步的 needs_more 也保留。全部原调用、872 份 raw、attempt、settlement、失败 processing 和独立审核逐表摘要不变，原 Core Review 仍只有一份 accepted。四份评估原费用合计 10,798 microUSD，恢复新增调用/费用均为 0；Topic 累计 5,986,853，历史 unknown 占用 1,543,720，上限仍为 20,000,000。worker 正常继续，5 分钟只读监测已恢复；这不表示 needs_more 已变充分或真实研究已通过最终 Plan Gate。目录读取的单次只读测量从 6.98 秒/414 条 SQL 降到 0.006 秒/6 条，整体大库恢复仍需执行完整科研观察与回执核验。证据见下方验收清单。

14:26 UTC 后续核验：原第 8 步空规划槽已保留为 stale，第 9 步 seek_evidence 已 validated 并继续补证。新的 Policy 选择再次偏移 search_scope，X128 的既有有界纠错完成一轮修正，未形成停止条件；原选择 34,293 microUSD 与纠错 39,459 microUSD 均保留。这两笔属于后续新研究，累计变为 6,060,605，unknown 占用仍为 1,543,720；四份旧评估的恢复仍为零新增调用，未重做 Core Review。

X129（2026-10-30）针对四份已付 Core Exploration：两份 needs_more 漏覆盖引用，一份 needs_more 引用包内原论文却被 trace-only 目录排除，一份明确带访问限制的 gap 被旧“相关候选全部读到”硬条件挡住。修复消费条件，保留三份 needs_more 与一份 gap；不补审、不造引用、不要求用户补论文。完整链路另发现兄弟评估发布导致全局快照变化、空 Policy job 旧观察、旧任务技术阻塞消解三个衔接点，均复用现有 pending-output、scope supersession 和 Core 回执验证机制。已检查归档 `runtime/evidence_selection.py`：它只做授权证据配对，不负责独立评估消费，故不迁回旧执行器。具体离线与真实续跑证据见 [X129 验收](../evaluation/manifests/core-exploration-recovery-20261030.json)。

X128 真实续跑核验（2026-10-30 12:28 UTC）：127 项最终离线回归通过；隔离副本复用原付费选择完成一次固定纠错，并进入正常 dispatcher，在首次外部搜索前暂停。真实同一 execution/run 已由普通 resume 进入 revision 3；第 2 步一次纠错通过，状态 validated / seek_evidence，worker 继续运行。原选择 30,638 microUSD 和单次 attempt 保留，新增纠错 32,742 microUSD；累计 5,813,122 microUSD，unknown 占用 1,543,720，Topic 上限 20,000,000。原六个成功成员、所有原始响应/processing/费用与独立审核保留，当前轮 Core Review 仍为一份，没有重新补审；后续状态以运行记录为准。

X128（2026-10-30）修复后续第 2 步批次选择的 `search_scope` 校验与纠错脱节：既有 need 被模型改写范围后，编译器抛普通错误而未给 R2 可纠错字段诊断。扩查补齐目标、需求、搜索上限与结论身份字段；不放宽冻结约束。复用当前 action_contract 的 typed failures、已有两轮 policy_task correction 和普通 resume；归档 model_recovery_adapter 只处理调用传输/元数据，不提供本层任务诊断，因此不迁回或另造恢复器。原 Core Review、已付补审、原选择和费用均保留。离线与真实续跑证据分别见 [X128 验收](../evaluation/manifests/policy-frozen-task-20261030.json)，仅该清单中的实际记录代表完成状态。

X127（2026-10-30）：19:11 北京时间，已成功发布 Core Review 的同轮接续在第 0 步三成员补证批次失败。某 DOI 重定向至 arXiv 摘要页后被按 HTML 拒绝；两名兄弟已完成，原搜索、筛选、关系审核和费用均保存。X123 的来源重选只覆盖 CoreSet 冻结前，这次是冻结后的 atom evidence 链，另有批次续跑与终端 Gate 未消解旧下载阻断。当前修复复用读取账、下载回执和 technical recovery，单篇失败自动跳过并继续已筛选来源，不要求用户补论文；逐跳 arXiv 规范化也已补齐。旧归档 user_material_imports 面向用户导入，无法替代本次自主处置，因此不复活该账本。恢复入口大型历史库的事务内重复扫描一并修正，仍完整重验科学绑定和预算。测试、真实副本重放与继续运行状态见 [X127 验证记录](../evaluation/manifests/atom-source-recovery-20261030.json)。以下状态均为当次维护的历史快照。

X127 离线验收完成：107 项回归、额外定向检查及历史等待/失败批次的完整 `plan_reviewed` 流程通过；测试夹具的旧预期、上下文上限及恢复派发计数修正与补验均留痕。真实库副本零外部调用恢复原 Policy、搜索、screen 和两名完成成员，直到第一项尚未发送的替代来源请求。北京时间 19:50，在备份和只读预检后，通过同一 technical-recovery 命令恢复原 execution/run，revision 2；恢复本身零调用、零新增费用。19:54 只读核验确认两个不可访问来源自动跳过、第三个来源已 admitted，旧模型记录、Core Review、完成成员和原下载失败均保持。此时新增研究费用 2,607 microUSD，原未知预留 1,543,720 microUSD 不变，Topic 上限仍为 20,000,000；后续研究继续正常计费，5 分钟只读监测已恢复。这不宣称真实研究已通过最终 Plan Gate。

2026-10-30 回执维护：用户授权恢复后，原 HTTP 500 已在第 2 次尝试成功，第 33 步完成；独立补审首轮返回 8 项合格判断，却因 v7 原始/投影摘要混比而未正式发布，执行保存为 failed。当前修复同时处理带合法回显的补审进度漏算，保留已付费结果并补测发布中断后的工程接续。本次用户已授权离线验证通过后复用原补审继续运行，禁止重买补审；当前验证与实际恢复结果见 [维护证据](../evaluation/manifests/core-review-receipt-20261030.json)。离线回归 109 项通过；最终默认字段规范化修复后补验 22 项，以及单轮/两轮两条 plan_reviewed 全流程。真实已付费响应在隔离副本完成唯一正式发布和旧阻塞解除，810 operations、811 raws、811 attempts/settlements 和费用逐表摘要不变，模型调用为 0。真实接续前驱保留 failed。北京时间 19:01:27，原已付费补审通过既有 Gate 正式发布为 accepted（13 findings），恢复阶段新增调用和费用均为 0；同轮工程接续已运行，5 分钟只读监测已恢复。运行证据保存在部署 staging 的 core-receipt-recovery-20261030，后续研究正常计费且仍受原 Topic 上限约束。以下先前状态均为各轮实施时快照。

X125–X126（2026-10-30）按用户确认的新策略替换“仅 not_sent 可自动恢复、普通 Policy 不自动补审”的当前行为。纯模型临时 HTTP/已关闭传输的网络故障最多四次尝试，未知费用不返还；原独立审核漏项最多两轮补审，保留已完成判断，科学否决进入修订。复用 R2 attempt、共享容量、correction slots 与原 Gate；历史授权追加命令回执，不改旧 config。详见 OPERATIONS 的 X125–X126。

X125–X126 首次实施前的历史现场：来源替换已完成，当前 CoreDraft 为 10 core + 7 supporting；run 暂停在第 33 步的 HTTP 500，独立 Core Review 有 8 项单位/适用条件需要补审。已结算 5,624,435 microUSD，未知预留 1,543,720 microUSD，Topic 上限 20,000,000 microUSD。本次仅离线实施及恢复预检，不恢复真实运行。以下 X123–X124 现场文字保留为该次维护时的历史快照。

离线验收完成：209 项定向回归通过，随后两处读取范围优化的 64 项补验通过，包含暂时故障恢复、两轮补审、普通 Policy 推进至 plan_reviewed 和终态零新增调用。浏览器已验证预检只读、追加授权后仍暂停。真实库隔离副本完成旧 schema 无损迁移和原 500/8 项漏审重放，809 份旧响应及全部原费用事实保留；其中科学结果仅为固定夹具，不能视为真实审核通过。该次真实只读预检为 paused / revision 13、无 worker、剩余 3 次传输尝试、8 项补审、零写入。各轮失败、修复与补验分别保存在 [验收记录](../evaluation/manifests/model-recovery-20261030.json)，不合并宣称一次无失败的全量回归。

X123–X124（2026-10-30）按用户最新要求由系统自主放弃或替换不可访问论文，不建立用户补件前置条件。替换原“来源清单一经接受就不可修订”的历史约束：CoreSet 尚未接受时，可基于真实来源访问回执，在冻结候选池内重新提出来源清单并走独立 Review；允许更少来源，不放宽覆盖审核。复用既有作者/Reviewer、不可变科学记录和费用账本，每轮最多 3 个恢复提案。研究树沿用来源失败消解机制，按已接受的修订链核对原下载回执，使已移出清单的技术失败不再阻断无关科研；unknown 和其他未决任务仍阻断。parser 复用单槽跨进程锁，改为取得锁前有界排队，等待与解析分别计时，并响应执行控制。

当前真实现场仍未恢复。只读核对确认 7/8 核心来源完成，当前必读阻塞仅为 arXiv 来源；SSRN 的访问失败保留，但不属于当前核心清单。18 个已准入 atom 中只有 15 个来自当前核心来源，其余 3 个来自未选入的论文；尚未形成 CoreSet。新实现和离线验证不改变这组运行事实。

本次离线验证最终通过 316 项定向测试，并在最新源码上通过“来源失败 → 重选 → 独立审核 → plan_reviewed”完整流程。首次完整流程曾因旧下载失败仍阻断研究树而失败，补齐按审核回执识别历史失败后，普通与来源恢复两种流程均通过；该失败与补验记录保存在 [验证清单](../evaluation/manifests/source-recovery-parser-20261030.json)。真实模型调用为 0，原 execution 控制、782 条调用记录、21 条 Core 记录及费用均未改变。

X120–X122（2026-10-30）确定新的新轮次执行边界：检索预算按 core 而不是按四种关系分别累积；最多 8 篇核心来源和 20 个 core atom，目标软下限为 10。每核首轮至少 4 个新查询并在搜索后先做独立评估，只有 `needs_more` 才允许第二轮；整个 core evidence 阶段硬顶 120 个新查询和 60 次完整读取。四种关系仍是判断维度，Core Exploration v2 通过覆盖账逐项声明，不强制每类都有来源。

来源 Review 通过后按最多 3 篇批处理；Policy 从系统提供的 eligible 目录中一次选择最多 3 个 atom need。worker 使用独立连接和 context，child job、R2 预算、terminal reuse、independent Critic 与 unknown 不重发边界保持。批次只 fan-in 科研摘要和 detail refs，不把 worker 全历史复制给 Policy。

新 Policy 投影默认使用科研记忆：命题、条件、关系、负面/边界结果、Review findings、科学 gap、当前必要动作码和真实预算。provider/JSON/重试/stale 等原始流水继续保存在 jobs、calls、raws 与 processing receipts，供恢复和 inspect；解决后不再进入默认上下文。旧冻结请求继续按原 projection 精确回放。当前 `exec-d6b9...` 保持 `paused / revision 39`，新设计不恢复或改写该轮。

真实 focused round `round-c464a27b297660d183de4b5d38898a4f` 已用独立配置启动并完成了 7/8 个已选核心来源处理。实际运行发现并修复了四处接线问题：`process_core_sources` 的成本预检不能要求 CoreDraft、科学 admission 必须用 keyword 传递 round、核心来源批次读取必须绑定当前已审核 Policy action，以及 batch 必须排除已有 blocking source wait。blocked source 仍保留为技术等待，不能重试时也不能占据后续可执行批次；全部必要读取都不可执行时，run 停在 `needs_resources`。

523ea68已正常恢复第38步17项关系响应，原调用、单次attempt、失败及2182 microUSD保持，恢复模型调用0；独立关系Critic随后完成。第40步又完成另一核心补证，目前2/15 sufficient，第41步已付Policy响应正常暂停保存。Topic已结算4998151 microUSD，历史unknown占用771860未变。X75简化source_pending：先定位未决调用的可能所属动作，再执行原归属核验；39项定向通过，真实只读结果一致，10.715秒/172条SQL降为0.008秒/4条，无数据库写入。证据pending_source_ancestors_20261030。

42df9dd真实恢复已正常发布call-bb1c原sufficient，全部原call/operation/attempt/失败保留，新增模型调用0，当前2/15 sufficient。旧第37步已付选择由系统判stale，第38步转向另一核心ev-7ec22。补证期间系统自行完成一次关系draft有界纠错（3791 microUSD），随后另一份17项关系响应的limitations重复为空字符串和非空列表，2182 microUSD已结算；已暂停到revision35。X54新结构证明只处理不合法空容器占位，148项相关测试通过，真实只读预览/pending ready，无数据库写入。完整来源暂停/正常resume恢复到plan_reviewed通过（216.15秒），原调用不重买，终态重放无新增调用；证据empty_duplicate_members_20261030。

额外理由的本地解释通过后，真实resume暴露另一处接线缺陷：Core待消费检查要求新processing已经存在，导致原可恢复响应仍blocked，第37步又支付55794 microUSD选择同核心补证。已在实际补证派发前暂停，原科学包未变。现复用同一unpublished验证，正常动作自动记录确定性processing后发布；67项定向检查通过，真实只读pending已ready。完整resume回归到plan_reviewed，217.31秒；原3次模型评估保持，额外派发仅消费原响应。先前一轮已到终点但旧派发计数断言失败，修正后通过。取消测试中手工apply才能继续的前置条件。证据core_saved_local_consumption_20261030。

第36步独立评估收到sufficient及额外verdict_reason，7177 microUSD已结算，正式发布被结构校验阻塞。现扩展已有R2解释投影并使补充理由在核心/作者上下文可见；真实原响应只读预览ready，准确科学包与判词未变。相关定向验证133项通过；三个完整fresh场景通过，四个工作区的额外理由可见性只读核验通过。尚未恢复真实发布，不把离线或只读验证当成科学资格。证据索引core_review_annotations_20261030；历史阶段检查如下。

第34步已重新独立评估并发布原选择器核心gap，费用7245 microUSD，当前2/15合格。第35步仍把该合格gap当成必须继续获得正面充分性的目标，选择费55419 microUSD；仅补提示未能约束真实行为。X105改在新观察的可补证目标目录中排除当前已合格核心，复用原Offer构造与阶段Gate；历史材料、旧付费包及后续阶段补证权限保持。

第三枚原needs_more已由正常消费者发布，原意见/call/operation/attempt/失败保持，恢复调用0。随后正常补证复用同轮解析来源，新增8事实、12关系审核，来源独立性仍not_established。第33步又选择已合格gap核心，选择费55325 microUSD；X105仅补清阶段提示：sufficient/gap均已满足当前核心，先覆盖其余未合格核心，不改变科学门禁或强制调度。一次只读观察采样45.21秒，主要为数据库读取；保留性能证据，未增加缓存或控制层。

第二枚核心已正常消费原call-f7ea响应，正式sufficient；原响应/operation/attempt完全保持，恢复调用0。目前2/15达到独立探索资格（1 sufficient、1 gap）。第三枚DORA核心原评估call-741b明确needs_more并提出4条搜索方向，但因附带结构化未解决问题被字段互斥限制阻塞。X105维护移除此冗余限制，原负面判词、问题说明、4946 microUSD费用和失败保留；先离线证明不会形成合格gap或绕过全核心Gate，再正常恢复补证。

## 当前菜单修复（X105维护）

真实Policy第24、25步存在已启用的独立core_exploration选项，但public target_ref均为空、说明一致。系统已有通用identity→证据别名机制，核心任务未接入；本次补齐任务投影与Offer绑定，不增加协议版本或规定模型的科学选择顺序。新字段仅进入新观察，原冻结观察和付费Policy包仍精确重放。

8a2f6fc恢复后的实际第26、27步已能看到准确目标；两枚核心的检索状态也正确为searched。第26步仍声称需要检索，不能将其模型解释当作数据库缺陷。原阶段提示只描述补证，现补齐既有反馈循环：同一核心已有独立评估选项时，建议先取得反馈，再根据needs_more继续补证，不先耗尽关系类型和额度。仅更新新观察的提示，不强制菜单顺序、不赋予科学充分性、不修改已付决策。

96559be后的第28步实际选择了独立核心评估，但目标展示修复遗漏最终action_contract的类型登记，导致有效选择被action_reference_invalid拒绝。这是工程回归；此前82项检查中的新用例只编译，未经过最终validator。现在强化该既有用例并补齐精确core_target类型约束，正常消费者复用原响应，无需再买Policy选择或付费纠错；完整fresh流程重新验收，失败与补验分开保留。

1b1d775恢复后原Policy响应已零调用消费；首次独立探索意见返回gap、6311 microUSD，但13条事实的显式review_refs没有重复列齐其已有绑定。这里不需要重新购买或改写独立意见：X105维护改用冻结输入包的准确fact→Review绑定验证，删除重复抄写要求，保留独立审核资格、显式引用校验及原科学判断。科学资格仍须正常消费者正式发布；只读预览不计作核心完成。

同一真实审核输入的性能取样显示，缺少外层read_scope时构包29.77秒，来源资格核验105次；在既有读取作用域内构包6.82秒且原packet完全相同。X75维护仅将纯action_packet入口接入scoped_read，不改变Policy架构、模型调用、科学内容或跨调用缓存边界。

首个正式核心检查点（first-core-checkpoint.json，源码d6910d08）：1/15已独立评估，结论gap。原意见指出具体验证器与oracle coverage差距尚缺独立复现，不能作普遍经验结论；原13事实及准确关系Review保留。原评估6311 microUSD，恢复零调用。本轮累计844740 microUSD，其中Policy494508；187个调用无同模型同system/user重复组、无多attempt操作。核对时下一Policy请求在途，历史771860占用继续保留；全核心Gate仍阻止Idea，真实Plan目标尚未达到。

后续第29步暴露了精确输入去重指标未覆盖的重复工作：观察在首个核心发布前已冻结、尚无模型任务，却在发布后才购买48490 microUSD的Policy选择，之后被全局快照检查判stale。第30步基于新观察再次选择同一核心。两笔原调用/费用保留；X46仅把未发送观察的既有过期检查提前，复用已有fresh观察，避免购买已知过期决策。不将第一检查点“相同输入重复为零”解释为整个后续流程没有重复工作。

## 后续简化：任务依赖与确定性JSON恢复（X119/X54）

X118实际resume发现两项集成问题：正常嵌套来源准入新增证据使原任务被全局快照比较误判stale；另一筛选响应四次重复了同值布尔字段，被统一按歧义拒绝。X119把继续资格限制到原任务实际依赖，并由现有调度重新检查未完成原任务；X54既有本地恢复新增同值成员证明。前者删去全局证据所有权/其他need计数比较，后者无需付费纠错。原过期原因、原响应和费用不删改，不增设修复控制器。

## 当前简化：统一来源草稿契约（X118）

用户要求系统自己纠正可修复错误，并允许替换过度复杂的历史设计。首个核心的关系作者返回全部候选加一个外来 ID，暴露了静态输出 schema 与消费者精确覆盖要求分离。X118取消这处重复约束，复用 source_draft 及原 R2 自动纠错；旧静态合同按注册的来源作者角色审计演进，不继续新增按 operation 授权的修复入口。独立科学意见不会获得此作者权限。

真实恢复已完成首项关系草稿的一次纠正和14项独立关系审核；原417个attempt与原响应、失败和费用保持。筛选的同值重复字段也已零调用恢复，随后发现四个候选中一个ID写错，暴露相同的schema/消费者约束分离。X118继续复用同一来源草稿策略，加入候选筛选和章节选择，不新增按角色独立的恢复控制流程；已有关系纠正请求的原system字节保持可验证。

只读性能取样发现一次Policy观察31.16秒，其中source_pending占11.63秒：56个来源操作逐个载入全部jobs。沿用X75读取边界，将已有所属任务遍历替换为准确的递归SQL，保持原输入及同execution限制；本次不调整Policy策略、预算或科学Gate。

方案参考 [Pydantic AI 输出校验](https://pydantic.dev/docs/ai/core-concepts/output/)、[LangChain 结构化输出](https://docs.langchain.com/oss/python/langchain/structured-output) 与 [Instructor 有界重试](https://python.useinstructor.com/concepts/retrying/) 的 schema 校验、具体错误反馈及有限次数原则；不引入新框架依赖。保留本项目原始响应、各次费用、unknown 和独立 Gate 的既有边界。

X117已经通过普通 resume 下载原 DOI 明确声明的完整 PDF，准确原文 hash 和 HTTP 失败历史保持；保护的88个既有模型操作没有重买。该版本完整离线 fresh 主链通过（179.15秒），真实第一核心尚未完成独立探索审核。

## 当前决定：通用主链稳定化与新的 fresh 轮次（2026-10-29，X114）

用户已明确授权实施通用主链修复、离线验收和新的 fresh-derived 研究轮次，直至首个独立审核合格的 plan_reviewed。该决定取代先前“只交接、暂不启动新轮”的阶段约束。新轮只继承原题与五份原始 PDF，旧科学轮保持历史，不专门补写旧来源绑定或迁移其科学结果。

只读复核发现两处正常路径问题：RuleReviewer 后仍返回提取前清单；已解析章节读取提前返回，未发布新 Scout 命中与论文的绑定。当前修复统一审核后端点投影及三条来源发布路径，保留原科学 Gate、响应、失败和费用；已有 Policy/恢复机制继续使用。原轮 12 篇处理完成、13 核心冻结但独立探索评估 0/13；这不是新轮验收结果。

本阶段先通过通用失败复现、保存结果恢复和离线完整链，再冻结新配置启动。Topic 总上限仍 20 美元，登记时可用 15.916280、历史保留占用 0.771860；启动前读实际账本。首个核心独立探索评估完成时核对进度和费用，继续至 plan_reviewed 或有证据的停止原因；不实验、不真实多 Topic、不恢复保护的旧案例。阶段性提交与普通 push 仅当前开发分支，保留用户 AGENTS.md 修改。实现、测试、真实运行和科学资格分别登记。

atomize的singular/plural兼容归属X54既有结构化输出投影，是原冻结schema下的无损格式维护；不归入X113科学补缺，也不按字段新建Feature。当前独立维护索引记录新源码/测试，原X54 frozen baseline/result/implementation/fixed_tests保持。

新fresh轮的12篇初始来源已完成；新的CoreDraft提出15核心、11支持、2背景和1排除。其独立CoreReview被准确章节覆盖检查阻塞，尚未冻结核心。X116先登记后扩展已有X113补审：分组意见未准确支持的atom/criterion按缺项处理，只有来源确属组内论文且至少一个准确支持时可申请；原报告单独仍不合格，原判断保留，补审负评可阻止接受。此决定替换X113初版固定validator实现的约束，保留完整科学义务；旧轮13核心的历史结果不因此更改。

后续X116独立补审新增14项、费用26205 microUSD，原5 findings保持；正常消费者已正式接受并冻结新15核心，探索0/15。首个核心补证在DOI返回仓储HTML时按协议needs_resources停稳，其余已读取材料保留。只读页面证据显示准确DOI及唯一公开PDF声明，因此登记X117复用现有有界下载和来源等待恢复；不改检索命中、不把HTML或下载失败作为科学结果。

## 当前恢复：CoreSet独立Review缺项追加（2026-10-29，X113）

本轮33候选、13拟选核心的原Review保存5 findings但缺21 checks（2 semantics、11 units、8非core relevance）。X113保持完整原Gate，采用专属授权和单child补充，旧判断锁在服务器而不作为补充prompt中的正面引导；新组合允许needs_revision，不继承原accepted锁正。复用X107执行/预算/回执机制，不借paper_selection权限。

真实child仅1 attempt/0.046824美元，原5 findings保持、新21完成，组合accepted；原0.047674美元Review及失败仍留存。主run以源码e21b0004恢复至running/revision4/epoch30，账本3.209981已结算、0.771860保留占用、16.018159可用。actual-completion-proof时尚待正式消费；后续actual-core-set-frozen.json证实正常pipeline以原5+补21组合accepted冻结13核心/3 coverage gaps。resume-progress-22.json进入逐核心探索，13 required/0 reviewed、usable_for_idea=false；这与全核心探索或Plan完成分别留证。

## 当前恢复：来源Review的强身份引用解释（2026-10-29，X112）

原独立Review用原输入PDF候选代指selected命中，冻结source_equivalences没有该pair；同名与accepted不能补足引用资格。X112显式处理器已实现，依同round输入raw/ingestion/parser及arXiv页眉证明工作身份，只映射原目录唯一selected引用，原科学判断、顺序、包、失败和费用保持。定向集成保留accepted与needs_revision各自Gate；真实CLI已apply并追加四处引用解释，原历史/单次attempt/预算不变；apply时正式Review记录为0；随后正常pipeline正式发布来源Review accepted，原调用/判断保持。此资格只覆盖来源选择审核，不代表CoreSet或Plan完成。selected版本仍未知，不证明PDF字节/版本等价，不授予正文/原子缓存复用。

## 当前决策：相关候选与本轮核心来源分开（2026-10-29，X111）

用户明确将本轮初始核心来源限制为最多12篇，可更少且不凑满；种子不自动选中，入选也计数。模型根据Topic相关性、技术覆盖、重复与互补提出选择，独立Reviewer审核后才形成必要读取集合。原相关性判断、未选来源及其待处理状态保留为辅助/候补/后续补证；其原子不能自动进入核心。旧X109/X110把所有accepted作为必读前置的历史策略由本决定替换，不重写历史处置或失败。

本次沿用已经创建的同Topic/round，复用本轮完成且身份/范围一致的解析、抽取、核验和原响应；X106禁止旧轮派生科学输入的边界保持。12限制paper而非atom，之后仍进行原子去重、独立CoreSet Review和全核心跨论文探索，四类关系与各科学Gate不变。接续通过显式冻结策略和既有R2事务保留旧执行配置、旧paused/revision8及同Topic累计20美元；首条合格plan_reviewed即停。契约、接续入口和分次验收分别见ARCHITECTURE、OPERATIONS与evaluation/README。

初次冻结Registry为valid226；独立单题组合用1篇核心来源、3个核心原子，经Source Review和全核心Gate到离线plan_reviewed，未实验。真实v1 apply后、worker启动前发现新execution沿用旧policy_run_id，保留原回执并追加v2 run绑定及未启动替换修复。28项定向补验后，原子替换生成exec-e4d153/policy-1492494d71c9ff6d queued，原exec-fc193合法stop；旧run、全部steps和费用逐字段不变。初次通过、发现、修复及真实本地apply分别留证，尚无新生产科学终态。

## 前序决定：Topic 核心前置与科学轮次（2026-10-28，X103–X106）

用户明确要求先从Topic检索/相关性评估确定核心，而不是由Idea引用反向缩小范围。旧首轮仅A3有独立need；补证论文新增原子不能证明全Topic逐一探索。新轮次复用Policy/R1/R2/X92/DFS，先独立审核TopicCoreSet，再逐核心探索评估；独立审核通过后自动继续，不增加人工确认点。四类关系不变，来源/发展/边界是探索深度。

旧Idea/Method/Review和策略反馈不进入新核心及作者/Reviewer，候选、heads、focus、selection、问题、待审、结论和DFS游标按round隔离。X106创建轮次时的决定取代跨轮派生材料复用：完全重跑，保留已核对原PDF，采用fresh-derived/v1；X111同轮恢复不重复这些已完成处理。新轮重新Topic规划/Audit、解析、抽取、核心审核和逐核心补证；旧partial、旧原子和证据链也不进入新科学输入。旧need责任按精确原始来源和技术内容关联，仅用于累计计数/费用；本轮新增补搜上限明确冻结，不把历史计数归零。

原20美元上限和0.771860美元占用延续；切换前已结算0.821652美元、可用18.406488美元，续跑以实际账本为准。未来unknown不获自动例外。首次合格plan_reviewed即停，旧paused/revision8不动，不实验、不真实多题、不加预算、不提交/push。

X103临时副本零发送恢复、X104/X105分层证据、X106 fresh单题/双题并行及一次冻结完整framework回归已保存；原7项失败与定向修复补验分别保留。真实fresh轮已完成新TopicContract/Audit和8条partial查询，原论文初筛263项保存262项的现场已保留，现已通过一次真实C2补齐；尚无新Idea/Method/Proposal/Plan。2026-10-28暂停快照结算1.126516美元、保留占用0.771860美元、可用18.101624美元；这是历史基线，续跑读实时R2账本。机器侧证据根为data_root/topic-core-round-20261028，契约及操作分别见ARCHITECTURE/OPERATIONS。

2026-10-29真实补漏execution exec-1c29b4aa782f4d64b4bb4fd2a8d66f4b已完成263项，新增42237 microUSD；该停点累计结算1.168753美元、保留占用0.771860美元、可用18.059387美元。一次恢复因重复核验保存响应耗CPU而技术暂停revision3，worker已退出，未新增其他模型费。读取复用55项定向通过；生产消费接线11项通过并改为真实Policy→Dispatcher路径，仍需恢复后正常发布，不修改旧23个output_waiting步骤。

随后正常来源处理推进到新的筛选批，当前exec-c58前缀执行技术暂停revision1。已保存assessment包含两个冗余closer，X108先登记后复用本地解析器并新增独立证明版本；73项定向检查及真实原响应临时副本零发送恢复通过，真实库只读preview显示15个最小删除候选、4种等价删除和唯一结构，3个原判断保持。另一个351候选缺2的Core输出沿用X107，完整上下文保留、仅child输出上限降低；47项定向检查及零发送预检通过。两项实际恢复仍由主执行分别留痕，不把语法解释当作科学接受。

2026-10-29用户明确授权自主恢复至首条合格plan_reviewed。X107保留原262项，通过同一C2单次槽位只购买缺项判断；v5原全候选上下文保留，系统合并并审计摘要。Core输出补入现有pending后复用Policy等待门禁，普通工程问题做通用最小修复，不再因此增加人工确认点。新unknown、预算不足或无可行科学路径仍保存可恢复停止原因；本轮不启动真实多Topic批次。

2026-10-29后续X109工程修复：原material_window只见最新12条rejected/supporting，已选待处理来源被挤出；现在保持12项默认上限，优先显示12项accepted，完整82项已选/79项待处理不变。阶段义务和菜单/直接门禁共同约束先来源、再核心、再逐核心探索，保留真实缺口检索。历史已执行查询另以原冻结包验证，33条query和5个search step保持原事实；初始Topic Gate有效，不等于所有查询处置或来源处理完成。源码、失败和定向补验证据分别见selected-source-window、core-source-handoff/phase-final-integration-ready.json及historical-decision/verification.json；真实续跑和组合结果另记。

X109后续补齐已付Policy选择的窄回放：只允许完整captured/stop/settled且selected仍一致enabled的原结果在正常发布控制下零发送消费，实际派发仍过fresh Gate。fresh单题组合已在168.36秒内到plan_reviewed，全核心先于作者、旧历史不变，重放新调用及实现/实验为0；这些均为离线证明，真实当前执行待主流程恢复。

X110现场为单个公共来源返回202及WAF挑战，却经旧resource_unavailable分支令整Topic needs_resources。新回执/来源等待复用原jobs/events和Policy；其余可执行来源继续，全部必要读取不可执行才停。旧question/失败不变、answered=false，不声称资源已提供；旧202/header仅离线分类而非新下载。最终只读快照85项已选/78项pending、12项其他读取可执行，结算1.964441美元/原占用0.771860美元未因修复改变。下载侧31项通过，pipeline5项通过，相关40通过/1旧断言失败后单项补验通过，全部失败与中断记录保留；真实续跑待主执行回执。

## 前序检索和恢复决定（历史）

原首轮任务（2026-10-28，P333-X98）：用户批准修复不可跳过的初始Topic检索和关键技术原子补搜，完成单题→双题组合及完整framework离线验收、登记与工作台更新后，自动在服务器运行新题到plan_reviewed。题目为AI Idea Bench source_index=3234/physical row341“推理时计算扩展”；20美元累计硬上限，近期优先可回溯、多平台、完整正文。生成模型沿用DeepSeek/GLM。此前“只做离线、不启动新题”的阶段约束已被本次明确授权取代；旧paused/revision8案例仍不恢复，实验、预算追加和Git提交/push仍不授权。

X101阶段曾停于已捕获的Policy HTTP400及未确认计费；输入修复、原请求回放与离线闭环已完成。用户随后明确授权P333-X102：完整保留该笔占用，在原20美元内自主续跑，不等账单、不重发旧请求。该例外只作用于精确绑定的原责任；原记录、预算计算、其他unknown和科学Gate不变。源码、状态、费用与原响应的对应关系见 `current-capabilities-v1.json` 的本轮验证项。

X92原子目标链没有回退；遗漏在流程约束和防跳过验收。X97固定Policy主动检索不能证明自主Policy无法绕过。X98以统一回执判定保护真实入口，并给未发送Review留下补搜推进窗口；不重写旧结果来制造通过。权威契约见ARCHITECTURE与OPERATIONS，实际状态以本轮结构化验收/运行记录为准。

原离线阶段任务（P333-X97）：实验执行入口暂时搁置，先完成新 Topic 到 ExperimentPlan 设计及独立评审。代码已实现明确 `research_plan / plan_reviewed` 停止目标，复用原研究树、评审与批次；先单题后两题并行的离线闭环及相关回归通过。两题复用固定研究 fixture，仅证明工程并发和停止边界，不代表科学质量 benchmark。后续真实 Topic/条目与 API 额度尚未确定，用户要求先完成离线验收。原暂停案例、响应、Review、失败和费用保持原样，不恢复、不调用真实模型、不提交或 push。当前证据见 [plan-review-offline-20261027.json](../evaluation/manifests/plan-review-offline-20261027.json)。

从当前范围进入实现/实验并非修改 profile 后直接继续：已冻结树的目标不可变，未来还需明确的回执交接协议和授权；Docker/SSH Backend 不属于本轮完成项。

当前登记一致性已修复（P333-X96）：完整211条校验通过。历史来源、当前引用与dirty输入快照分别核验，原验收结果及旧基线保留。详情见[登记修复报告](../evaluation/manifests/registry-repair-20261027.json)及[evaluation说明](../evaluation/README.md)。下方历史段落中的Registry阻塞不代表当前状态；当前课题继续paused/revision8。

当前任务（2026-10-27）：用户已批准本地收尾、迁移至个人 Linux 容器并转为远程开发，工程迁移与离线/只读验收已完成。服务器保存活动代码、环境、材料、数据库与输出，本机保留 Codex、VS Code 和浏览器；本地原副本暂时全部保留。已保存44个旧worktree及完整dirty/untracked，完成分批校验、环境重建和恢复检查。后续从本机进入任务时先读取机器侧access.json并连接已确认的SSH Host；只在服务器活动目录修改代码。当前案例继续 `paused/revision8`，不恢复、不入批次、不调用真实科研模型、不运行真实 Docker/GPU 实验，不追加预算、不提交或 push。操作约定见 [OPERATIONS 远程开发与迁移](OPERATIONS.md#linux-远程开发与迁移2026-10-27工程验收完成)，进度以 [TASKS](TASKS.md) 及实际验收记录为准。

迁移使用持久化项目根下的 `repos/framework`、`repos/legacy`、`data` 和 `runtime`。框架与 PDF parser 使用独立 Linux 环境，本次固定 Python 3.13.5；新环境生成自己的身份，旧 Windows 冻结记录原样保留。工作台复用同一CLI，监听服务器回环8781，本机通过SSH转发8782访问；容器可见GPU不能证明实验Backend已可用，明确执行入口待负责人提供。迁移不新增科研API或数据库schema，不为迁移重写历史路径、预算或Review。

当前能力基线为P333-X92原子证据闭环、X93单Topic优先DFS、X94跨Topic批次到preparation_ready，三个增量已按顺序独立离线验收并完成双Topic组合闭环。不同Topic并行，同Topic只深入一条路径；科学受阻才回退，第一条preparation_ready即停。X95 workbench/v2首屏仅当前任务，完整历史/实验/配置按需读取，原workbench/v1以view=full保留。源码存在、离线通过和真实科学有效性分别报告。失败、补验及源码绑定见[原子证据、DFS与批次交接](handoffs/evidence-dfs-batch-2026-10-27.md)。

迁移前工作台已于2026-10-27获授权重新加载并完成真实库只读检查，案例仍paused/revision8，原库和预算未变。约1.15GB真实库首屏从13,795,129降至81,986字节，最终隔离单请求序列为9.68–10.76秒；不能用9.2MB固定fixture的0.353秒代替实际性能。证据分别为workbench_reload_validation和workbench_lazy_validation。服务器首屏81,986字节，连续请求中位1.7332秒，SSH隧道中位1.9679秒；已验证SSH重连、服务重启与恢复快照。详细失败/补验、Linux兼容修复及未接通的实验Backend见server_migration_validation。本地暂时保留全部原件，长期使用后另行评估清理。

历史基线：X92实施前核对时，案例paused/revision8、owner释放、监测不存在，源码与当时X91的261文件指纹一致，原库hash、余额和记录未变。该历史run的产物仍应称“已有论文的来源证据图”：17条边全部篇内，40/40是查询处置覆盖，不代表原子驱动补证充分性。历史run没有触发新原子补证；X92的新闭环仅经固定HTTP与临时SQLite验收，见atom_evidence_validation。DFS与持久批次证据见research_dfs_validation、evidence_dfs_batch_validation，工作台固定数据对比见workbench_loading_validation。旧“下一步恢复当前run”不再是当前任务。

历史交付（X91，2026-10-26）：当前任务视图、合格Plan程序交接准备、有来源的科学重开、原文要求分类、受限定义搬移/引用及评审变化归因已接入代码。沿用现有SQLite、R2、任务、ReviewPacket和单人Review，不新增工作流或审核Agent。新选择包为selection/v4，新作者为experiment-plan-design/v4；旧冻结消息和绑定原样回放。详细规则见ARCHITECTURE首节，验收与同run预览见R5交接§32及current-capabilities-v1.json#current_state_handoff_validation。

当前真实执行：用户已暂停X90，preparation execution exec-b77417f7ec32400ea41a287b2b7df907为paused/control revision8，owner已释放，preparation-x90-5监测已删除。当前Plan头仍v9（rv-690936be1e5a774cd0271e090c48f0925556613e1eaf98728d07b20b1ee4aace），rq:rq-3核心意见未通过。v7/v8当时确实eligible，原Policy却使用旧focus及已替代任务继续改稿；v9拒绝涉及未修改的既存条件，不能笼统称为本轮回退。原Reviewer未提供新协议的字段引用，不能追补原输出伪称自动归因成功。

保留原Plan、Review、两份实现候选、原始响应、失败和费用，原库148 operations/150 attempts、16版本/16Review bundles。topic已结算$4.650726/可用$15.105852；本execution已结算$0.717473/可用$4.282527，两层hold/unknown均0，两层金额不相加。材料额度仍为下载1 GiB、存储4 GiB、单项512 MiB。科研恢复仍未授权，工作台重启与只读浏览不等于apply/resume。若未来另获授权恢复当前课题，仍需Designer处理v9核心缺陷再独立Review；不回滚v8或替v9改成通过。

历史边界：X87引入稳定准备任务与文件清单，X88按授权恢复；X89引入原文本有界纠正和局部修订，X90按授权续跑并生成v7/v8/v9。X89原坏JSON响应已由原第一个纠正槽位消费，不再是当前等待原因；原失败、收费和旧预览仍保留。各次启动截面、验收、余额和旧监测状态分别保存在R5交接§28–31及结构化能力索引，不作为当前状态。

当前工程进展：X77接通资源目录、获取/构建工具、SSH/GPU、调度和材料隔离；X85明确其职责：具体科学参数由Designer提出、经独立Review，Implementation完成准备产物；用户只提供外部资源，开发者不代填。X77离线验收保留于autonomous_preparation_validation；X81/X84真实尝试不代表全部能力已线上验收。正式实验仍未授权。

历史工程进展：X76完成Bridge首次operation登记及原回执收口修复、执行规格草案、合成计算和固定响应闭环；38项定向测试通过，零科研模型调用、原库未写入。第三模型及实验subject配置尚未绑定；compute前置证明、多模型/多轮/条件展开和资源隔离仍是执行接线待办。保持Plan-only completed，未启动下一run。见R5交接§17及execution_preparation_validation。

已完成阶段：Plan-only run policy-b8485f72d48b4bd9 / exec-ffe6069dae6c41b690d67c948838ca60 已于2026-10-25 19:07:37（Asia/Shanghai）完成plan_reviewed；Plan v3单个独立Review1/1、R1 eligible，执行前义务仍partial/open。最终Plan/评审原文和验证报告已导出，当时课题累计$3.933233，Plan阶段$0.257725；该run owner已释放、原监测已删除。后续X81只授权新准备，不恢复此run。见R5交接§16及plan_only_final。
历史过程：X73因作者执行绑定校验阻塞，X74零费用恢复并进行科学修订，随后用户暂停做X75性能优化，再获授权续接并完成。原失败、暂停、版本和费用均保留；当前终态以上方为准。


> 本文件保存**关键文件、架构、不变量、术语和决策记录**，供后续对话/工程接手时快速恢复上下文。当前路线见 [plan](plan.md)，任务清单见 [TASKS](TASKS.md)，阶段交接见 `docs/handoffs/`。

当前Topic→Proposal真实验证已完成并导出：Idea v2→Method v4→Proposal v1，Proposal三份有效评审、R1 eligible，正式proposal_reviewed；40/40查询处置通过程序验证，无实验。第8组阅读表述已追加事实勘误：该来源提取3节、6条准入证据，未进入本次作者材料且未显式引用；原理由保留，未采用原因不明。新观察区分阅读/准入/作者材料/引用，后续Plan-only现已完成；X81新增准备授权，正式实验仍未授权。完整导出与核对见现有handoff及current-capabilities-v1.json#live_topic_to_proposal_final。

## 1. 基础能力与历史验收（R1–R4）

R1（Feature Registry `P333-X44`）已完成候选版本、阶段审核资格和唯一 promotion 的离线验证。R2（`P333-X45`）已接通调用归属、课题预算、控制与精确恢复，冻结源码最终 436 passed，摘要见 `current-capabilities-v1.json#r2_validation`。当前 R3 已完成离线工程验证：550 passed / 155.10s，源码与前序失败记录见 `current-capabilities-v1.json#r3_validation`；Registry 仍为未提交的 `in_progress`，不沿用 R2 通过数。当时工作树未提交、真实研究 workspace 未启用；这些历史工程检查不表示科学有效。R3–R5 的范围见 [plan](plan.md) §0。

R4（`P333-X47`）已完成离线工程验收：浅色五页工作台、人工版本/契约编辑、引用定位、原始审核与真实控制、配置版本。框架 582 项、浏览器 13 项分别通过，wheel 资源已核验；源码与失败记录见 r4_validation。复用 R1/R2/R3，不启用真实课题，Registry 仍为未提交的 in_progress。

| 当前权威 | 边界 |
|---|---|
| `research.service.ResearchService` | 不可变版本/head/依赖、统一 eligibility、事务性 promotion；沿用同一个 research.db 和账本 |
| 版本化阶段评审 | light-v1 为 Idea/Method 单评、Proposal 三评；旧 v1 三评及仲裁保留历史；系统构造 packet 并绑定实际调用 |
| `eligible` | 仅授权该版本进入指定下一阶段；不等于科学证明或执行许可 |
| 当前选择 | R3 显式指定候选与逐项比较理由，R1 重查 eligible/CAS；独立 P2 批次保留稳定选择，不自动 merge |
| 科研观察/动作 | 事务科学快照与精确 refs；自动作者完成后程序安排独立 Review，再将结果交回 Policy；补证等其余专家仍返回 Policy |
| `policy.science.PolicyScienceService` | mandate、family、问题/策略、累计工作与独立进展核对；不拥有资金账本 |
| 结论与待办 | 分类结论及持久用户回答；`design_ready` 只交接计划设计，`empirically_validated=false` |
| `execution.service.RuntimeService` | root job、课题/run/action 累计预算、控制请求与生效状态、owner epoch |
| `execution.operations.OperationService` | 固定 operation、逐 attempt、raw/结算/处理/续接事实；unknown 不盲重发 |
| 运行恢复 | 精确回执与保存响应；不以制品数量判断成功；stop 终结 run，pause 允许续接 |
| rollback | 新选择决策或恢复为新科学版本；不倒拨版本号、不重置费用或 unknown |
| 历史 | 旧 accepted 无 R1 绑定为 `legacy_unbound`；原始制品、审核、失败、费用不改写 |
| 验证 | R3 为 550 passed，源码与失败记录见 r3_validation；R1/R2 与旧 249 passed 各绑定原源码 |

当前新 Policy 使用 `research/offers-v2`：程序冻结事务绑定，模型在一次调用中选择 Offer 并填写科研任务，独立行动审计与 R1 科学审核职责分开。旧 `research/v1` 和 stage-policy 只保留历史/明确 fake 回归用途；不按客户端方法存在与否选择协议，不用菜单文本代替模型科研理由。

R3 默认最多 3 个活跃 Idea artifact，fork 也占位，同 artifact 修订不加位；family 承接跨候选历史。候选、整族与单路线放弃分别处理，重开须原因和容量检查，旧策略另需审计。系统不设置低的全局修订硬上限；同一作者修订及其审计/Review 合计一轮，默认连续 5 轮独立核对无进展关闭该问题/策略路线。技术 unknown 留在 R2，不算科学失败，也不能换版本重买。

资源预检失败不写 scientific admission。上传来源按 manifest/hash 保存不可变字节并进入 P1a；metadata rejected 的正文读取在轻策略下绑定真实 Policy 决定和程序授权，旧策略仍验证原审计，不能直接换取科学资格。新作者合同允许原逻辑输出最多两次额外有界纠正，原响应保留，unknown 与科学否决不重抽。

`P333-X64` 已取消按步数设置执行窗口；步骤编号和旧checkpoint仅供审计、恢复。已提交动作通过实际命令回执补齐step/outcome，新动作仍受预算、执行权、用户控制和合法动作约束。撤销选择只在禁止发送的审核维护边界内提交。该变更不自动启动真实研究。

### 1.1 历史 P0–P4b 快照

下表和段落保存旧阶段上下文；其中“通过”“gate”“当前”均指原 handoff 的源码/运行，不作为 R1 或当前低概率课题的验收。

| 项 | 值 |
|---|---|
| 阶段 | P0/P1/P2 已验收；P3 gate 达到；P4a v3 sandbox；P4b 3-topic 2 positive / 1 inconclusive；UI-1/UI-2 完成；P4c/P5 未启动 |
| branch | `codex/framework-migration` |
| P0 起始 HEAD | `460d4cd475fd00c89081cdd110f1b236ec55261d` |
| P0 文档提交 | `ddac4f7`（docs: establish phase 0 plan, context, and tasks） |
| P1a 实现 | `src/edara/framework/p1a/`（commits `b83d03c`、`599d234`）；fake + live 均通过 |
| P1a fake 证据 | `runtime-data/p1a-slice-20261020-v7`：20 sections / 3 selected / 6 admitted / 1 relation / 7 reviews / $0（fixture，不是科学结果） |
| P1a live 证据 | `runtime-data/p1a-live-20261020-03`：20 sections / 3 selected / 3 atom + 2 statement / 4 relation / 9 reviews / 7,217 微美元；0 unknown/not_sent |
| P1a 限制 | reviewer 是 `rule-source-fidelity/v1`，不是独立科学 Review；只选 3 个 section；无真实 kill 注入；不宣称科学有效性 |
| P1b 实现 | `src/edara/framework/p1b/`（GapFinder/NearestWork/Ideator/Critic/compare/promote/prune/brief/rollback） |
| P1b live 证据 | 同 workspace `runtime-data/p1a-live-20261020-03`：2 gaps / 10 nearest work（6 gap + 4 idea 继承）/ 2 ideas / 2 idea critic + 4 edge critic / 1 compare / 1 promoted / 1 pruned / 1 latest brief；8,162 微美元 |
| P1 合计 | 15,379 微美元（P1a 7,217 + P1b 8,162）≤ $1 |
| P1b 限制 | 第二个 gap 未生成分支；idea 级 NearestWork 继承 gap 检索；NearestWork 未做语义审核；Critic 是跨模型但非同行评审；branch budget 已分配但硬约束仍是全局 600,000；无实验 |
| 工作树 | 仅 `docs/GROUP-MEETING-2026-10-19.md` 为用户修改，未触碰 |
| 归档真实 run | `4ee7e52b4ead42db8059459cb82c0a3c`，campaign `phase4-proposal-validation-20261019-01` |
| run 状态 | `paused=true`、`stopped=false`；P0 归档，不再 resume |
| 真实 run 源码 | M3 `a5340ca78acbfd0df77ea35ee3dd86ba57b1661cb4ad400f81d249558c48d6b7` |
| M4 准备 | `bed62bdc...` / `f1bba4e`，maintenance-04 已安装/离线验证，**未激活到 run** |
| 正式 science 制品 | 0 |
| 独立 Review / 候选 / Proposal | 0 / 0 / 0；仅 1 个初始 `problem_anchor` |
| 读集记录 | 1,304 |
| 模型调用 operation | 284（attempts 292） |
| 摘要 operation | 202（attempts 209） |
| 已结算 / unknown 预留 | 3,555,788 / 477,771 微美元 |
| 旧测试清单 | 旧记录中的 207 个文件/约 1,348 个用例不能表示当前工作树的测试数量 |
| 旧 test catalog | 271 个 current path 全部不存在；只作历史 |
| 旧 feature registry | 168 features；397 个 fixed test 引用中 278 个文件不存在；混合历史 |

当前结论：系统有可信的检索/解析/读集/账本/checkpoint 骨架；科研闭环仍未打通。P0 完成文档对账与基线；P1a 把“单篇 → atom/statement → relation → source-fidelity review → Evidence Map”在 fake/live 跑通；P1b 在同一个 P1a 证据库上完成 gap → nearest work → 2 idea branches → 独立 Critic（idea + edge）→ compare/promote/prune → Decision Brief。P1 合计 15,379 微美元。P2 已用 5 篇本地论文完成跨论文图、3 gaps/ideas、1 method、merge/promote/prune、4 条 review batch、4 条 recovery 与受控 stale/rollback；P2 花费 78,491 微美元，P1+P2 合计 93,870 微美元。P2 本地 gate 达到（带限制）：102 P2 collected tests、10 CLI、review batch 4、recovery 表；stale 是受控演练，无实验。P3 已在同一 P2 workspace 上产出中文 Proposal：12 claims 全部带 evidence ID，Final Reviewer accepted_with_limits（readability 5 / traceability 5 / grounding 4 / falsifiability 5），14 项 Rubric 全部评分，P3 花费 14,144 微美元；P1+P2+P3 合计 108,014 微美元。动态 rubric 已有 versioned registry/observations/learner；P4a 用 6 个合成变体验证 v2/v3：v2 因 overclaim 退步被拒绝，v3 无回归且改进 no_evidence/no_unknowns/overclaim，sandbox 激活，default 保持 v1。P4b 单 topic 8/9；3-topic multi-topic：3D/medical positive、RL inconclusive；总体 B1 6胜2负1平、B2 7胜2负、B3 9胜。row-6215 已 materialize 未跑。人工盲评 deferred。所有结果仍是 prospective decision aid，不是科学有效性证明。

## 2. 目标架构（P1 起）

```text
Frame → Scout → Atomizer → Linker → GapFinder → NearestWork
      → Ideator → Critic → Designer → Editor → Final Reviewer
```

- **Policy**：科研指挥官，输出 `intent + target`，事件驱动；不直接调工具。
- **Subagents**：Scout（检索/获取/解析/PaperOutline）、Atomizer（按 section 提取）、Linker（证据边）、GapFinder（图 motif）、Ideator（方向）、Critic（独立评审）、Designer（Method/Plan）、Editor（装配）、Final Reviewer（终审）。
- **证据图**：全局、累积、共享；节点/边 + Condition + canonical Mechanism；图是 artifact 的派生索引。
- **方向树**：局部、竞争、可回退；Branch/Statepoint/Budget；全局证据不被分支失败删除。
- **Runtime**：SQLite job queue + lease + 幂等提交；不以 LangGraph 为核心；LangChain 暂留 subagent 内部。

## 3. 关键文件

### 3.0 R1/R2 与 R3 当前实现

| 文件 | 职责 |
|---|---|
| `research/models.py`、`research/store.py`、`research/service.py` | 精确命令、不可变记录、版本/依赖/资格与 promotion；读方法不建表 |
| `research/reviews.py`、`research/fake.py` | 独立综合评审、逐项仲裁、调用回执核验；fake 明示且不可冒充 live |
| `p2/state.py`、`p2/agents.py`、`p3/agents.py` | 旧阶段消费者适配统一服务；Method/Proposal 绑定父版本 |
| `policy/runtime.py` | CLI/Policy/UI 共用三 reviewer 与 arbiter 配置构造 |
| `ui/research_api.py` | 只读快照及显式命令；审核异步 worker 使用独立 DB/client |
| `tests/framework/test_research_*.py` | 版本、scope、依赖、审核资格、幂等和 API 边界验证 |
| `execution/service.py`、`execution/context.py`、`execution/operations.py` | R2 唯一执行身份、控制、累计资金和 operation 恢复边界 |
| `policy/research_observation.py`、`policy/models.py`、`policy/validator.py` | R3 科学快照、具体动作类型与确定性前提检查 |
| `policy/loop.py`、`policy/actions.py`、`policy/dispatch.py` | 决策/审计/新快照检查/单次委派/结果记录；默认研究协议与历史批次隔离 |
| `policy/materials.py`、`scout/admission.py` | 上传字节快照、P1a 准入，以及经真实审计允许的 metadata 拒绝来源正文读取 |
| `policy/authoring.py` | 一个持久作者格式修复 slot；共享原科研 admission 与 R2 预算，不代替 Review |
| `policy/science.py`、`policy/science_models.py` | mandate、family、问题/策略停滞、进展核对、用户待办和结论 |
| `ui/policy_api.py`、`ui/static/app.js` | 只读科研观察/决定/方向进展与显式回答；现有 UI 的最小接入，非 R4 重做 |
| `tests/framework/test_policy_actions.py`、`test_policy_research_loop.py`、`test_policy_authoring.py`、`test_policy_science.py` | R3 动作、闭环恢复、格式修复及科学计数边界；结果见 r3_validation |

### 3.1 归档实现参考

本表中的旧 runtime/storage/literature 路径在 `archive/pre-legacy-retirement-20261020` 查阅。R1 适配 `proposal_facts` 的版本/head/依赖失效逻辑与 TaskPackage 的冻结输入原则，沿用 `ArtifactRead` / `RevisionRecord`。R3 迁移 TaskPackage 的限定材料/能力思想及 `research_progress` 的内容指纹、谱系与进展去重；旧包依赖已退休的 Repository/执行器，只迁移机制，不恢复旧 ScienceRepository 或另一套费用账本。

| 文件 | 作用 | 备注 |
|---|---|---|
| `src/edara/framework/runtime/host.py` | 归档 live 并发/唤醒 | 当前由薄 runner 替代 |
| `src/edara/framework/runtime/control.py` | Policy 控制图 | 目标形态参考，不保留 LangGraph 依赖 |
| `src/edara/framework/runtime/task_graph.py` | 任务执行图 | 目标 subagent/job 的参考 |
| `src/edara/framework/storage/live_calls.py` | 调用/预算/unknown 账本 | 规则保留，P1 适配新表 |
| `src/edara/framework/storage/science_repository.py` | 科学观察/任务包 | 需拆小、去全量 coverage |
| `src/edara/framework/storage/science_submission.py` | 科学提交 | 需 partial admission；参考 `_record_extraction_modules` |
| `src/edara/framework/storage/proposal_repository.py` | Proposal 链 | P3 参考 |
| `src/edara/framework/design/rubrics_data.py` | 14 项 Rubrics | 保留为 Proposal Review checklist |
| `src/edara/framework/providers/live.py` | 真实模型/重试/容量 | 规则保留，P1 适配 |
| `src/edara/framework/literature/` | 检索/解析/Docling | 保留 |
| `src/edara/framework/storage/blobs.py` | 内容寻址 | 保留 |

### 3.2 P1a 已实现

| 路径 | 作用 |
|---|---|
| `src/edara/framework/p1a/models.py` | AtomDraft/StatementDraft/RelationDraft/PolicyDecision 合同 |
| `src/edara/framework/p1a/db.py` | 最小 `research.db` schema/migration |
| `src/edara/framework/p1a/ingest.py` | 本地 PDF/Markdown/JSON ingest；Docling markdown 分节；argument-spine 选择 |
| `src/edara/framework/p1a/client.py` | Fake/Live ModelClient；prepared/dispatching/received_raw/received/unknown；reserve/held |
| `src/edara/framework/p1a/agents.py` | Atomizer/Linker/RuleReviewer/Evidence Map |
| `src/edara/framework/p1a/policy.py` | P1a RulePolicy；decision 记录 |
| `src/edara/framework/p1a/runner.py` | job loop、reconcile、budget、Evidence Map |
| `src/edara/framework/p1a/cli.py` | `edara-p1a run/status/export` |
| `tests/framework/test_p1a_slice.py` | golden slice、partial admission、quote gate、coverage、unknown、budget、mode |
| `tests/framework/test_p1a_live_ledger.py` | 预算 reservation/held 原子性 |
| `tests/fixtures/p1a/paper.md` | 固定 fake 论文 |

### 3.3 P1b 已实现

| 路径 | 作用 |
|---|---|
| `src/edara/framework/p1b/models.py` | Gap/Idea/Critic/Work 合同与允许 motif/operator |
| `src/edara/framework/p1b/db.py` | P1b 表、statepoint、comparison、brief；`reviews.scores` |
| `src/edara/framework/p1b/search.py` | arXiv Atom 检索、显式失败；fake search |
| `src/edara/framework/p1b/agents.py` | GapFinder、NearestWork、Ideator、Critic、Comparator、promote/prune、Decision Brief、rollback |
| `src/edara/framework/p1b/policy.py` | P1b action 序列 |
| `src/edara/framework/p1b/runner.py` | P1b job loop、独立预算、失败保留 |
| `src/edara/framework/p1b/cli.py` | `edara-p1b run/status/export/rollback` |
| `src/edara/framework/p1b/fake.py` | 无付费的 deterministic fixture |
| `tests/framework/test_p1b_slice.py` | gap/branch/compare/prune/brief/rollback/CLI |
| `tests/framework/test_p1b_search.py` | arXiv Atom 解析与 fake search |

### 3.4 P3 已实现

| 路径 | 作用 |
|---|---|
| `src/edara/framework/p3/models.py` | Proposal/Claim/FinalReview 合同 |
| `src/edara/framework/p3/agents.py` | Editor、Final Reviewer、Proposal writer |
| `src/edara/framework/p3/rubrics.py` | 14 Rubric 版本、evaluation、observation、候选/激活 |
| `src/edara/framework/p3/runner.py` | P3 job loop、p3 预算、revision/re-review |
| `src/edara/framework/p3/cli.py` | 11 个 CLI 命令 |
| `src/edara/framework/p3/fake.py` | deterministic fixture |
| `tests/framework/test_p3_slice.py` | Proposal/incomplete/reject/CLI |

### 3.5 P4a 已实现

| 路径 | 作用 |
|---|---|
| `src/edara/framework/p4a/experiment.py` | 合成变体、独立 judge、严格 gate、report |
| `src/edara/framework/p3/rubrics.py` | v2 candidate、sandbox 激活/回退 |
| `src/edara/framework/p4a/cli.py` | `run/status/recompute/report/rubrics` |
| `tests/framework/test_p4a_rubric_evolution.py` | 3 个 P4a tests |

### 3.6 P4b 已实现

| 路径 | 作用 |
|---|---|
| `src/edara/framework/p4b/experiment.py` | B1/B2/B3 baseline、结构指标、blind pairwise、report |
| `src/edara/framework/p4b/cli.py` | `run/status/recompute/report/multitopic` |
| `src/edara/framework/p4b/multitopic.py` | 多 topic manifest、聚合报告 |
| `src/edara/framework/bench/case.py` | AI Idea Bench public row 校验/materialize |
| `src/edara/framework/bench/cli.py` | `inspect/list/materialize/papers/p2-manifest/run-row` |
| `src/edara/framework/bench/pipeline.py` | row → P2 → P3 → P4b 一键流水线 |
| `src/edara/framework/provider_compat.py` | provider shape 归一化（null/alias/conditions） |
| `src/edara/framework/scout/` | Scout v1：检索→reference；admission 走 P1a |
| `src/edara/framework/p1a/parser.py` | P1a PDF 解析；Docling 隔离子进程 |
| `src/edara/framework/ui/server.py` | FastAPI workspace 视图与显式控制；新科研命令转 research_api |
| `src/edara/framework/ui/static/` | 既有原生 JS 控制台；R4 才重做工作台 |
| `tests/framework/test_ui_server.py` | 既有 UI/HITL 与 DB 快照回归 |
| `docs/handoffs/system-cleanup.md` | 计划对账/provider 兼容/legacy audit |
| `docs/handoffs/full-flow-row-6215.md` | Scout→admission→6/7-paper→P3 v4→P4b 闭环 |
| `docs/handoffs/current-v4.md` | 历史 row-6215 Proposal v4，不是 R1 当前科研状态 |
| `src/edara/framework/p2/incremental.py` | P2 派生图受控重建；旧 P3 Proposal 不动 |
| `src/edara/framework/p2/supplement.py` | Policy 触发的一次补证：reference→admission→retarget |
| `src/edara/framework/scout/query.py` | 短查询规划；避免长标题 OR 噪声 |
| `src/edara/framework/scout/sources.py` | OpenAlex/Crossref/Semantic Scholar metadata client |
| `src/edara/framework/p3/agents.py` | Final Reviewer 过滤未知 criterion 占位（provider normalization） |
| `src/edara/framework/policy/state.py` | 只读 mission state inspector |
| `src/edara/framework/policy/loop.py` | DeepSeek PolicyLoop + GLM 高风险审计 |
| `src/edara/framework/p2/quarantine.py` | out-of-scope paper 审计隔离 |
| `evaluation/manifests/current-capabilities-v1.json` | R1 前能力快照；R1 以 Registry `P333-X44` 与绑定检查为准 |
| `tests/framework/test_p4b_baseline.py` | 4 个 P4b tests |
| `tests/framework/test_bench_adapter.py` | 7 个 bench adapter tests |

### 3.7 历史 P4c 路径设想（当前不按此表新建）

| 路径 | 作用 |
|---|---|
| `runtime/jobs.py` | multi-paper job queue、lease、幂等 |
| `runtime/policy_loop.py` | 事件驱动 Policy |
| `runtime/agents/scout.py` | 检索/获取/解析/outline |
| `runtime/agents/atomizer.py` | atom/statement + quote |
| `runtime/agents/linker.py` | 证据边 |
| `runtime/agents/gapfinder.py` | gap motifs |
| `runtime/agents/ideator.py` | idea + operator |
| `runtime/agents/critic.py` | 独立 Review |
| `runtime/agents/brief.py` | Decision Brief 装配 |
| `domain/frame.py` | Frame（provided/derived） |
| `storage/research_db.py` | 新 schema/连接 |
| `storage/evidence_cards.py` | Evidence Card |
| `storage/branches.py` | Branch/Statepoint/Budget |

### 3.5 计划删除/归档

- 删除：`runtime/graph.py`、`runtime/policy.py`、`runtime/workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个 sync 测试（P1a；只被测试引用）。
- 归档：逐案 maintenance/attempt/continuation、5 条反馈 lane（P2）。
- 冻结：`study_*`、`report_*`、`experiments`（P2，optional）。
- 历史：旧 test-catalog/feature-registry、旧 handoff、旧 plan/architecture/operations（Git/历史索引保留）。

## 4. 数据模型与不变量

### 4.1 对象

`Frame / Paper / Section / Span / Atom / Statement / Mechanism / Condition / Gap / Idea / Review / Branch / Statepoint / Job / Call / Decision`。

### 4.2 不变量

1. **admission 与阶段资格分开**：来源有效只产生 `admitted`；R1 `eligible` 来自匹配版本/packet/调用的独立审核，不是科学证明。
2. **claim 必须有 exact quote/span**；没有 quote 不能 admitted。
3. **不做 source 抽象摘要**；上下文压缩只做抽取式 Evidence Card + 导航 outline。
4. **图不授予资格**：来源 evidence 与 `research_versions/review_bundles` 各有职责；图计数不能替代审核。
5. **Condition 是一等节点**；`conflict` 必须条件可比，否则记 `bounds`。
6. **Mechanism canonical**；论文内 atom 是实例；合并/别名需 Reviewer。
7. **证据全局，方向局部**；分支失败不删除全局 evidence。
8. **回退不删除**：追加撤销/切回选择决策；恢复旧内容产生新版本，不倒拨版本号。制品、费用、unknown 与旧审核保留。
9. **预算花费不可退**；未花分配可回收；unknown hold 不因 prune 释放。
10. **unknown 不盲重发**；not_sent 有界重试；代码异常暂停。
11. **Review 独立**：Reviewer 不看作者对话/摘要，只看 artifact + source + frame。
12. **科学修订产生新版本**；保留旧审核与费用，不盲重发同一绑定；`insufficient` 不产生资格。旧固定一次修订策略已被 R1 取代。
13. **旧 run 保留原始证据**；授权的文件迁移允许复制完整工作区并只读验收，不改写研究身份、响应、费用和失败，不自动升级 schema 或恢复执行。
14. **一次科研委派一个动作**：作者、评审、选择分别执行，补证不触发隐藏科学链；每次新决策绑定科学快照与真实 job。
15. **family 历史不重置**：重命名、fork、换 run 或拆分问题不清除累计科学工作；停滞依据独立核对，技术未决不冒充科学无进展。
16. **运行终态与科学结论分开**：完成 job 或输出 Proposal 不是科学成功；`design_ready` 不授权实验执行，R5 仍需 ExperimentPlan、资源与结果审计。

### 4.3 Review codes

| code | 性质 | 处理 |
|---|---|---|
| `quote_missing` / `quote_not_support` / `source_unauthorized` | blocking | claim rejected |
| `condition_unknown` / `limitation_missing` | non-blocking | accepted_with_limits |
| `coverage_gap` / `baseline_missing` | non-blocking | gap/finding |
| `insufficient_context` | 非科学负评 | 补 quote/read_section |
| `insufficient_repeat` | 停止 | open issue，不再循环 |

## 5. 决策记录（ADR）

| ID | 决策 | 理由 | 状态 |
|---|---|---|---|
| ADR-001 | 首个交付 Evidence Map + Decision Brief，不先追完整 Proposal | 先证明科研前半段可用；失败也留下价值 | accepted |
| ADR-002 | 当前 phase4 run 归档，不再 resume | 0 正式 science；继续投入边际收益低 | accepted |
| ADR-003 | 目标 runtime 不用 LangGraph，改薄 job queue | 当前 LangGraph 产生两套图/host、588MB checkpoint、2.49MB prompt；工程负担未下降 | accepted（P1 验证） |
| ADR-004 | Policy 保留为科研指挥官 | 用户目标是有状态的自适应 autoresearch；当前问题是菜单/状态，不是 Policy 本身 | accepted |
| ADR-005 | Policy 动作用高层 intent + target | 避免模型直接调工具/越权；subagent 内部才用工具循环 | accepted |
| ADR-006 | 证据图 claim 级 + Condition 节点 + canonical Mechanism | 支持 gap/transfer/combine；条件可比是冲突判断前提 | accepted |
| ADR-007 | 图是 artifact 的派生视图 | 避免两套权威；可重建、可审计 | accepted |
| ADR-008 | 压缩用抽取式 Evidence Card，不做 source 抽象摘要 | 避免摘要丢条件/细节导致来源审查失败 | accepted |
| ADR-009 | Review：claim 硬 Gate + 覆盖软 Gate；允许 insufficient | 该过的过、该缺的缺；避免全或无和无限循环 | accepted |
| ADR-010 | 证据全局 + 方向树；失败 scout 不删论文 | 搜索/证据是累积的；竞争只发生在 idea/method | accepted |
| ADR-011 | 方向树 best-first/beam；statepoint 回退保留历史 | 研究奖励稀疏，先不上 MCTS；回退不删除证据/费用 | accepted |
| ADR-012 | P1 拆 P1a/P1b | 避免运行时+数据模型+科研流程同时重写 | accepted |
| ADR-013 | 每个 gap/idea 独立 NearestWork | 防止旧想法当新想法；Critic 必须有最近邻证据 | accepted |
| ADR-014 | P0 先清理文档并建三份主文档 | 旧 plan/registry/catalog 会误导；先统一事实 | accepted |
| ADR-015 | P3 只做可读性/可追溯性验收，不宣称科学有效性 | 用户选择；科学评价放 P4 可选 | accepted |
| ADR-016 | P1a 只做单篇本地 ingest，不执行外部检索/近邻 | 先把来源保真与 Evidence Map 跑通；近邻检索从 P1b 开始 | accepted |
| ADR-017 | P1a 的 Reviewer 是 `rule-source-fidelity/v1`，只做 quote/endpoint/coverage 机械检查 | 不把机械检查冒充独立科学 Review；科学 Critic 在 P1b/P2 | accepted |
| ADR-018 | P1a 使用独立 `research.db`，不写旧 `application.sqlite` | 隔离旧 run；旧库只读；P2 再统一 schema | accepted |
| ADR-019 | P1a live 预算按 quote 原子 reservation，unknown 保留 held | 防止双花/丢失；live 单篇仍需凭证 | accepted |
| ADR-020 | P1b 追加到同一 P1a `research.db`，用 `jobs.phase='p1b'` 隔离预算与调用 | 保留 P1a 证据权威；不复制两份 evidence | accepted |
| ADR-021 | NearestWork 是 arXiv 查询表，不是语义最近邻 | 明确检索边界；语义相关性留给后续 Review | accepted |
| ADR-022 | P1b 只给第一个 grounded gap 生成 2 个分支，其余 gap 保留 | 避免一次扩张；多 gap 分支树留 P2 | accepted |
| ADR-023 | P1b Critic 使用跨模型 GLM profile，非同行评审 | 提供独立视角但不冒充科学接受 | accepted |
| ADR-024 | 14 Rubrics v1 冻结；新标准只能以版本化 candidate 追加 | 保留旧评分/旧版本；不原地改标准 | accepted |
| ADR-025 | rubric 更新必须有多 run outcome 观察 + held-out validation，显式 activate | 不自动用单次结果改标准；防止自我循环 | accepted |
| ADR-026 | rubric scope 预留 topic/condition key；当前只有 default | 未来可按 topic 绑定不同版本 | accepted |
| ADR-027 | 自动 rubric 候选必须逐变体不降级，不能只看总 weak 数 | 防止一个总数掩盖单例回归 | accepted |
| ADR-028 | 无人工盲评时，新候选只能在 sandbox 试验；default 不自动改 | 自动 proxy 不等于人评 | accepted |
| ADR-029 | 新候选必须同时不劣于 v1 和上一候选 | 防止相对旧候选的隐式退步 | accepted |
| ADR-030 | P4b 使用 B1/B2/B3 三种 baseline + 盲评，不只比“可读性” | 防止只证明系统能写 Proposal 而非有增量 | accepted |
| ADR-031 | 自动 judge 的 8/9 只算 provisional，不替代人工盲评 | 单 judge/单 topic 不足以科学接受 | accepted |
| ADR-032 | P3 命令面正式调整：`init/ask/ingest` 不再实现，`tree` 取代 `status --tree` | 当前 UI/CLI 已覆盖实际用法 | accepted |
| ADR-033 | P4a/P4b/bench/UI 是 extension，不是原 P4 Gate；人工盲评/JEV/memory/实验仍未做 | 防止扩展冒充原始验收 | accepted |
| ADR-034 | 旧 ScienceRepository 测试保留为历史债，不静默删除/跳过，也不纳入当前 gate | 先决定 archive-vs-repair | superseded：已按归档 tag 退休 |
| ADR-035 | R1 统一不可变版本、阶段审核资格和唯一 promotion | 替换整行 hash、按旧 status 提升与隐式 merge；复用旧版本/依赖边界，保留全部历史 | 已有绑定源码的离线记录；未提交、未启用真实课题 |
| ADR-036 | R2 统一 root job/operation、累计预算、控制与原操作恢复 | 新 run 不重置资金；unknown 不盲重发；科学状态回退不倒拨版本 | 已有绑定源码的离线记录；未提交、未启用真实课题 |
| ADR-037 | R3 Policy 使用具体科研动作、科学快照、mandate/family 与独立进展核对 | 收回 P2/P3/supplement 内嵌的科研决策；不重写 R1 Gate，不另建资金账本 | `in_progress`（未提交）；代码与最小 API/UI 已通过离线验证 |
| ADR-038 | 历史100步窗口策略已由P333-X64替换；用户待办与分类结论保留 | 当前不按步骤数停止或准入；设计合格不冒充实验有效 | 旧窗口只读保留；新调度依赖R2预算/控制及实际科研状态 |
| ADR-039 | 活动开发与运行迁至服务器个人持久化目录，本机保留交互入口和完整迁移前副本 | 本地空间紧张；环境、研究数据与运行文件集中保存，工作台经SSH隧道访问 | 用户已批准，实施与验收进行中；暂停案例不恢复，实验Backend另行接通 |

## 6. 历史清理

- `HANDOFF-plan333.md`、`HANDOFF-plan333-round2.md`、`HANDOFF-2026-10-18.md` 已移入 `docs/history/`，只在历史索引中保留，不再作为当前执行依据。
- `docs/docset.json` 的 target manual document count 已与实际文档列表对齐（16），避免“目标 15 / 实际 16”的旧账。
- 旧 `build/` 是生成物，不纳入源码提交；旧 `plan222.md` 只作为 Rubrics v1 冻结来源保留。
- 旧 `ScienceRepository` 已从当前树删除；tag `archive/pre-legacy-retirement-20261020` 保留快照；old `edara-framework` 入口已移除。

## 7. 术语

- **Atom**：来源绑定的机制主张（mechanism/conditions/effect/limitations/span）。
- **Statement**：来源绑定的经验发现（dataset/metric/baseline/result/conditions/span）。
- **Evidence Card**：claim + exact quote(s) + conditions + limitations + source；压缩的唯一合法形态。
- **Gap**：图上的结构机会（冲突、未测条件、缺桥、缺基线等）。
- **Idea**：gap 子图 + operator + 预测/反例 + 最近邻 + 验证草图。
- **Branch**：一条竞争性研究方向；有预算、状态、statepoint。
- **Statepoint**：分支已提交 job/artifact 的执行位置；回退指针，不是 DB 副本。
- **NearestWork**：针对 gap/idea 的最近邻检索与差异表。
- **Admission / Acceptance**：来源有效 / 科学 Review 通过。

## 8. 证据与命令

P0 基线证据：[p0-baseline-20261020.json](../evaluation/manifests/p0-baseline-20261020.json)。当前 run 的只读观测仍可用冻结解释器/observer；不要用开发树直接 resume 旧 run。

常用只读核对：

```powershell
git status --short --branch
git log -1 --oneline
# SQLite 只读：mode=ro + PRAGMA query_only=ON
```

测试统一走 `python tools/test_runner.py run -- ...`；P0 不做代码测试。旧 run 的 request/response/blob/账本/checkpoint 保持只读。

## 9. 文档地图

| 文档 | 作用 |
|---|---|
| [plan.md](plan.md) | 当前路线图：做什么、怎么做、阶段/验收 |
| `CONTEXT.md` | 本文件：关键文件、架构、决策、术语 |
| [TASKS.md](TASKS.md) | 可勾选任务清单与证据路径 |
| `docs/handoffs/phaseN.md` | 每阶段交接快照 |
| [history/README.md](history/README.md) | 历史文档/证据索引，不作为当前验收 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 当前/目标架构说明 |
| [OPERATIONS.md](OPERATIONS.md) | 操作、恢复、安全边界 |
| [evaluation/README.md](../evaluation/README.md) | 证据分层与当前验收状态 |

## 10. 未知与待验证

- 单篇 2–3 个 atom 是否能稳定通过 claim 硬 Gate；P1a 验证。
- 抽取式 Evidence Card 是否足以支撑 gap/idea；P1b 验证。
- NearestWork 的检索质量/成本；P1b 验证。
- 方向树 breadth/depth 与预算的最佳组合；P2 验证。
- 不做抽象摘要是否会导致上下文超限；P1a/P1b 观察。
- P3 只做可读性验收，科学有效性仍未证明；P4 可选人工盲评/baseline。
- X120–X122 已完成实现与离线主链验证前，不把并发能力、紧凑上下文或批次通过当成真实科研完成。

## 11. 维护规则

- 每阶段开始/结束更新本文件"当前状态"。
- 新决策追加 ADR；不删除旧 ADR，状态可标 superseded。
- 关键文件变化同步"关键文件"表。
- 不把运行流水写进本文件；流水进 handoff/manifest。
- 历史文档只追加索引，不改写；用户文件不动。
