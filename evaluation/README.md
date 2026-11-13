# 评价与验收

## Design oversight evaluation protocol

Compare a stable system baseline, prompt-only enhancement and structured design oversight under matched task inputs, model roles, retrieval boundaries and total budgets. Retain accounting/authorization in every condition. Ablate stage distinctions, action routing and stable progress separately. Freeze task identities, costs and stopping rules before calls; development r1–r21 are not independent evaluation samples.

Report unsupported factual claims, false blocks/false releases, unproductive revision cycles, scientific Plan qualification, evidence-bound contribution contrast, expense and elapsed time separately. Joint qualified-and-valuable yield uses all assigned tasks as denominator, including honest stops and engineering failures. Use both must-stop cases and justified-continue cases. Independent blind novelty/value judgments are required for research claims; model grades and fixture pass rates are auxiliary. Sample size, reviewers and paid evaluation authorization are not yet frozen; no effect or non-inferiority claim is made.


## candidate-comparison/v2：离线验收口径

新协议的工程成功指标是经独立 Review 合格的 Plan，另列新颖性确认状态；比较器只排序和识别有据重复，不授资格。固定响应验收覆盖两候选、仅双重复后第三候选、顺序 Review／两次修订／换候选、不可用比较器、全部拒绝或重复的科研终态，以及正常原树到 Plan。真实 `LiveModelClient.prepare_json` 与固定 HTTP 验证闭合输出契约、非法引用、有界新纠错 attempt 和 unknown 不重发。

历史三路 v1 指标与费用保留原意。离线固定响应证明程序行为，不证明研究新颖性、真实模型质量或实际闭环成功率。r18 是旧协议的工程阻塞记录，不恢复、不重写；新真实运行需独立授权和冻结身份。验收绑定见 Feature Registry 的 `P333-X160`。

[X160 验收记录](manifests/candidate-comparison-v2-20261112.json) 绑定源码、输入基线和各轮测试，保留初次失败、修复补验、3 项起始 HEAD 基线失败及未完成测试。X160 条目单独核验通过；全表历史 ID 校验问题仍保留，不以本次离线验收推断全表通过。

## X159：证据评估短引用与传输边界

证据评估现在只向模型提供稳定的 `p1..pn` / `e1..en` 别名，schema 不再要求复写长问题或证据 ID；消费者按当前 packet 的精确映射恢复完整身份。完整 ID 的历史 fixture 只做无损规范化，未知、重复、越界和额外解释字段仍拒绝。fixed fixture 的 2 项短引用测试通过，Policy 集成测试 9 项通过；同文件既有的 zero-hit `paused`/`output_blocked` 基线差异单独保留。

首次真实探针暴露 GLM `output_correction` 在 `131072` 输出上限下等待 30 分钟后 `ReadTimeout`，原操作被保留为 `outcome_unknown`，占款约 `$0.173535`，没有任何自动重发。后续 live 证据评估和字段修复应使用有界 profile；该运行不是 portfolio 质量结果，也不能用于新旧新颖性比较。证据摘要见 [X159 manifest](manifests/evidence-assessment-alias-20261110.json)。

有界 profile 的第二次真实探针通过短引用路径后，暴露了一个独立的 portfolio 推进门缺失：系统在只有一个 Idea lineage 时就开始 Method。探针已在 Method v2 后停止，已结算约 `$0.802387`、占款为零；没有生成 portfolio receipt，也没有进入第二/第三个方向。Offer 与最终 binding 已增加 `selection_ready` receipt winner 门；后续又补齐选中 winner 被下游 Review 推翻时的 superseding receipt、旧选择失效、禁止直接改选 sibling、下游 reopen 预算和二次失效停机。`tests/framework/test_idea_portfolio.py` 19 项通过，仍不是有效 portfolio 真实结果。

r3 新身份真实复验又在三方向扩展前发现：首个 Idea 修复并 eligible 后，单路 `qualified_route_progress_available` 保护仍会阻止创建新的独立 Idea，系统只能在证据读取之间循环，无法达到三个 direction。r3 在 24 步后停止，结算 `$0.971372`、占款和 unknown 均为零，只有 1 个 lineage、2 个 Idea 版本、0 个 Method、0 个 receipt。该 run 只作为真实工程失败证据；portfolio 定向测试现为 19 项通过，并需新 r4 身份复验。

## X158：可信约束 Idea Portfolio 与 Grounded Yield

`idea-portfolio/v1` 将 Idea 生成视为受可信约束的质量多样性搜索，而不是一次文本打分。每个 topic 先冻结三个不同 lineage/operator 的方向，每个方向最多依据自己的独立 Idea Review 修复一次，随后由一个独立 reviewer 对匿名候选输出四个 novelty 子项、四个 actionability 子项、带引用 hard fail 和完整 pairwise `duplicate/variant/related/distinct` 关系。系统以 bottleneck 最小值、方向合并和确定性 frontier 计算 receipt；reviewer 不产生 winner、promotion 或加权总分。

`Trusted Yield@3` 的主口径是：在可信候选内，按 `duplicate/variant` 合并方向后，能同时满足 novelty 与 actionability 阈值并保持 `related/distinct` 的最大候选数。报告另列 `novelty_limited`、`actionability_limited`、方向覆盖、hard fail、候选成本和 winner。低于 novelty 目标不阻断后续 Method/Proposal/Plan，但在 receipt 中显式标记；没有可信候选或 receipt stale 时不得选择。`idea-portfolio-report/v1` 只读复算并校验 receipt，不改变旧 KDD、Proposal 或 Plan 报告。

winner 失效链单列 `supersedes_portfolio_id`、`invalidation_ref`、`invalidated_winner_version_id`、`reselect_reason` 和 `reselect_generation`。第一次失效必须重新 Review、重新计算 frontier 并重新选择；第二次失效停止自动重选。这些字段只证明恢复控制，不证明新 Idea 更有新颖性或研究质量。

自动化测试只证明选择、拒绝、stale 和费用/unknown 边界；单个 LLM 的 novelty/actionability 判断仍不是全局新颖性或人工同行评审。不得据此声明 SOTA、RSI、显著优于 baseline 或所有 topic 都能交付。

## X151：原生开题至 Policy 首步的离线接线

新增固定响应测试从公开输入准备、原生 bootstrap、轮次创建和 rubric 绑定开始，实际进入 PolicyWorkerManager、R2 和原 Dispatcher，以一个真实待答动作结束；不手工设研究树或科学通过状态。覆盖两个目标的单题、双题及混合目标并发；另注入一题首步前错误，验证另一题继续、消息/错误码可见、精确身份的 JSON/HTML 部分交付可读且没有虚构 Policy 行。未知 ID 仍拒绝读取，已有轮次目标不可改。

四组离线检查分别为 32、70、23、1 项通过，存在重叠，去重为 104 项。最后一组补验默认导出在同轮次已有旧 Policy 行时仍指向新执行的首步前失败；指定旧 ID 的历史读取保留。

这些测试证明目标、执行与错误展示接线，不证明真实模型能完成 Plan 或指导质量提升。原始失败批次和诊断结果保持历史含义；rubrics 和指导未改，未发付费请求。

修复源码 `f774815982`，见 [X151 源码与日志绑定](manifests/round-goal-entry-fix-20261105.json)。仅离线验收，未启动下一轮真实运行。

## 完整 Plan 四题真实入口验证（2026-11-05）

源码 `53c488e8d6` 的新批四题均开题成功，但持久化轮次目标固定为 `plan_reviewed`，与冻结 `plan_delivered` 不一致，首个 Policy 步骤前即被权限检查拦截。完整及合格 Plan 均为 0/4，结算 $0.033760，本批占款零。单题无网络复现 2 项通过，证明共同初始化缺陷，不能算多题相互干扰或科研质量失败。见 [真实收尾摘要](manifests/aiib-plan-delivery-r2-closeout-20261105.json)。

此前 X150 的预算测试和开题检查分别通过，未覆盖“原生开题→轮次采用→首个 Policy 入口”的目标身份一致性。下一步离线验收应串起该入口，覆盖两个目标而非直接手工构造研究树。阶段 Review 与作者修订未发生，本批不能验证 rubrics 或指导收益。

## X150：取消阶段预留，保留原累计硬上限

以大上下文与大输出配置验证 `plan_delivered` 和 `plan_reviewed` 的首次 Policy 请求均可在同一 $7 上限内取得原 R2 许可，未预留四个作者及其假设纠错费用。另检查正常改进、收尾作者、失败账单、unknown 保留及并发预算限制。历史 X148 预留断言由当前测试取代，原验收记录及失败证据保留；不将离线请求许可称为真实模型调用或完整 Plan 成功。

验收源码 `a98337d368` 与 [分轮日志摘要](manifests/plan-budget-cap-20261105.json) 绑定。当前 132 项断言通过：完整交付 12、预算 6、相邻回归 112、冻结配置 2；初次新增夹具设置错误和定向补验分开保留。

## X149：指导校准与通用反例

Policy v6／rubrics v7 的离线验证检查旧指导哈希、职责项集合、精确祖先与范围投影，以及目标退化、反证误迁移、上游定义冲突三个通用案例。固定 Reviewer 响应仍由原生 Gate 判定；缺陷、原评审与责任阶段保留。另验证新版指导与完整 Plan 收尾共用同一作者流程。它证明机制接线与边界，不证明模型更会判断或方案质量提高；需另行冻结真实模型与预算开展对照。

X147—X149 的 [最终离线验收](manifests/plan-recovery-delivery-calibration-20261105.json) 绑定提交、源码/测试哈希及原日志摘要。454 项初次集成为 448 通过、6 失败；3 项代码缺陷经修复后在相关 51 项中通过，3 项旧夹具失败在未修改基线复现，改用原生暂停后相关 12 项通过。额外 4 项单题/双题流程与 14 项批次/问答检查通过。所有集合分开报告，未将初次失败改写为通过，也未重复整轮长链测试。

## X148：完整交付与评审通过分别验收

精确 Review 等待和阶段 handoff 授权续接的 88 项定向测试通过，见 [收尾校验验收](manifests/closing-validation-20261106.json)。保存的真实失败输入只读复验通过；不等于真实 Plan 已完成。

`plan_delivered` 的分子是有完整内容、相容版本闭包且原执行证明成立的 Plan；严格通过分子另由独立 Review 与科学资格确认。未评审/带缺陷的完整计划不得计入 `plan_reviewed`。缺失仍按全批分母报告，不填作质量零分。固定响应用例验证原预算硬边界、闭合策略后的交付、工程隔离、未决保留及回答续接，不能证明真实 Reviewer 判断改善或任意题目必然完成。

## 通用恢复第二批离线验证（X147）

新增测试覆盖失败分支释放另一课题的 FIFO、旧请求发送栅栏、准备/完成筛选新增命中、来源 raw JSON 纠错、嵌套 schema 精确引用诊断与种子身份冲突。结合原共享容量、unknown、公开下载恢复、作者纠错及 AIIB 测试，第一组合计 105 项通过。初次回归发现诊断扩展影响原回执对比，已改为独立诊断字段；未知调用继续保留，已作废未发送子任务的旧阻断断言按新契约更新。没有真实模型评估或历史 run 恢复。

## AIIB 修复后五题复跑（2026-11-05）

冻结源码 `17f9c304547080e5f5138c5bfde4c978978513b1`，新身份复跑同五题，模型/角色/指导/预算保持；原 run 只读、不续跑。严格通过标准为五题全部独立评审合格 Plan，本轮 **0/5，未通过**。五题均有完整终态与部分成果导出，结算 $5.438504、占款零，400 次 HTTP、407 个逻辑操作、13 次输出纠错。见 [脱敏结果与制品哈希](manifests/aiib-recovery-rerun-closeout-20261105.json)。

82 在技术检索受阻后请求用户；7144、4717、33 暴露筛选输入漂移及遗留 FIFO 票据；10541 经 3 份 Idea、2 份 Method、4 份 Proposal 后，末位 Reviewer 两次字段纠错均含范围外引用，恢复耗尽封存。没有 Plan，未评分成果不填成质量零分；两个已完成 Reviewer 通过不替代完整三评。

新 motivation 更新依赖并推进 Review 已触发，其他指定修复路径未触发或未获证明。原生有界重规划、普通筛选等待和 Method 回退修订有成功实例，不能替代未触发路径的覆盖。反证迁移、上下游忠实整合和 Reviewer 漏检另有记录，不将审核通过当科学真值。

最终只读核对 **77/78 通过**。失败是 10541 的 r03 元数据 MMLU 与实际 MMCU PDF 不一致；原分发文件、旧批和新批字节相同，准备阶段没有识别身份错配。旧记录与失败保留。完整运行及分析留在仓库外，仓库只保存脱敏摘要；本轮未做外评、其他 agent、消融或实验，不支持 SOTA、RSI 或组件因果结论。

## 公开来源恢复离线验收（X146，2026-11-05）

验收绑定源码 `5ce48e80aa`，见 [分轮结果和文件哈希](manifests/public-source-recovery-20261105.json)。扩大回归 152 通过、5 失败，均为下面列出的既有测试问题；这些测试修正后所在两文件共 19 项另行通过。15 个完整流程场景全部通过。各轮有重叠，不相加为独立通过数，也不宣称一次无失败的全量回归。

未修改的 3 项旧失败先在 f7fe0370cf 重现；临时库只读核对显示来源均已 retry_ready、attempt_count 为 1，但读取菜单被 task_isolated_after_recovery 屏蔽。修复只调整当前失败投影，原断言不变后 3 项全部通过；补充权限和只读边界后，test_public_source_wait.py 共 15 项通过。原失败记录与 X145 验收不覆盖、不改写。

相邻检查另有 5 项基线既有测试问题：4 项仍断言旧的整次执行失败，而现契约已隔离失败任务并保留 waiting；1 项人工历史夹具漏掉从 task-failure/v1 引入时就存在的 failure_id。只修正这些测试的契约断言与夹具，未改相应运行行为；相关 19 项通过。原 3 项下载恢复测试的断言保持不变。

## 通用工程恢复离线验收（X145，2026-11-05）

验收绑定源码 `4f9fb32337`，详见 [完整结果与已知失败](manifests/engineering-recovery-20261105.json)。

以临时数据库和固定响应复现并验证容量等待原操作恢复、同来源不同目标隔离、unknown 禁止旁路、观察器终态竞争、显式 motivation 依赖修订及紧凑诊断。使用项目 test_runner，记录失败复现及相邻回归；不操作真实研究库、不启动付费模型。新文件 `tests/framework/test_engineering_recovery.py` 的 8 项、观察器竞争的 3 项均通过；并发与 Registry 组合 56 项通过，主链消费者组合 99 项通过。相邻组合最初 165 通过/4 失败，其中新测试夹具缺少 mandate 已补齐并复验，另外 3 项 `test_public_source_wait.py` 失败在未修改的 6b51f7b 基线也复现。保留每次真实结果，不把补验拼成一次全绿运行。此验收证明工程边界，不替代新批次可靠性或 Plan 科学质量验证。

## AI Idea Bench 2025 开发试跑（X144，2026-11-05）

本批已收尾，冻结源码 `0354cee8ad55c3cab72847f445d4f360a24fe90e`：5/5 明确终态、0/5 合格 Plan；550 次 HTTP、553 个逻辑操作，结算 $2.340282、占款零。五题均因工程/契约问题封存，质量缺失不填零。最终只读 71 项边界/会计核对通过，不是科学质量验收。详见 [脱敏收尾摘要及原制品哈希](manifests/aiib-development-closeout-20261105.json)；完整草稿、Review、响应和复盘留在仓库外。

真实运行发现准备夹具未覆盖的 Reviewer 等待、同源兄弟任务冲突及观察器竞态疑点，另发现来源修订与固定 motivation 依赖不一致；全部保留且未修复。82 有 4 版 Idea，4717 有 2 版 Idea/2 版 Method，其余各 1 版 Idea；没有 Proposal/Plan，不能评价 proposer 跨阶段整合或声称组件收益、RSI、SOTA。

离线证据见 [AIIB 准备验收](manifests/aiib-native-preparation-20261105.json)：新增最终 8 项通过，相邻组合 72 通过、1 项旧恢复判例失败；该失败在修改前 b877 版本独立复现，原代码和判例未改。初次提取初始化函数的参数遗漏及修正记录分别保留，不声称全量测试一次全绿。

本次用户选择官方公开案例对应的五个 topic：82、7144、4717、33、10541。每题固定五篇 inspiration PDF，生成仍用现有 DeepSeek＋GLM 角色、高思考参数、Policy v5、scope v2 与 rubrics v6。允许满足冻结来源边界的主动补证；不向生成流程提供目标论文答案或基线方案。

本批为开发试跑：至独立评审 Plan 或明确停止，每题最多 $7、合计 $35，最多两题活跃；不新增题级时限，不运行实验、外评、基线 agent 或消融。五题均进入分母，失败不换题、不修复续跑，不将质量缺失填零。采用作者挑选的案例及现代生成模型，不能直接对历史全榜或宣称 SOTA。

当前新增离线验收覆盖公开材料隔离、五种子绑定、逐题累积预算、双题名额、工程失败后其他题继续、重复启动拒绝、unknown 占款保留及完整部分交付。既有来源边界、输出恢复和 KDD Topic→Plan 固定响应回归一并检查。真实结果在仓库外保存，最终以冻结源码及逐题原始回执报告，不把 fixture 成功当成科学结果。


## 下一批共用配置的离线冻结（2026-11-04）

`development-common-config-20261104-v1.json` 记录本轮明确选择的开发配置；没有修改运行源码、创建研究数据库或调用模型。验证包括原生 ModelProfile 校验、配置冻结幂等、案例边界的内存绑定、v6 的 5／8／4／8 项投影、阶段 Reviewer 次数，以及新 Plan 包的字段指导标记。完整模型和 parser 配置在工作区冻结，Git 仅保留参数说明与哈希。

当前冻结共用设置，尚未冻结准确案例和逐题材料；三题及 $21 是后续使用验收意向，不是已启动实验。模型、价格与容量沿用历史快照，在线可用性和科学效果未在本次重新验证。讲解中的历史成功/失败案例来自旧配置，不用于计算新版通过率；不同阶段的 Review 独立性也不等于不同模型家族或无相关偏差。

## 离线可用性收尾（X143，2026-11-04）

本轮验收区分三件事：工程恢复是否可达、停止后能否交付已有内容、模型科学判断是否正确。使用 fake provider 检查原生纠错、局部失败隔离、预算/unknown、旧请求零追加调用重放和中断后的回执消费；现有 Topic→Plan 与精确导出检查继续保留。交付验证覆盖原版本及证据保留、未评审稿不升级、合格 Plan 精确依赖、只读 CLI/HTTP、导出故障不掩盖原失败及不可覆盖的快照。

保存的真实 Review 错误仅在新临时库离线重放，后续引用修补由 scripted fake provider 提供，目的是验证恢复衔接和原判词不改写；它不证明真实模型会选择正确引用。原单步校准关闭了生产有界纠错，不能将 33／48 的结构有效率作为完整系统交付率。没有新付费校准或 benchmark，新增 Plan 字段说明的实际行为收益尚未验证。失败与补验分别留存，具体证据见 `current-capabilities-v1.json#offline_closeout_20261104`。

## 第二轮开发结论与当前候选验收（2026-11-04）

六题均为旧开发集，第 1、10 题获得原生合格 Plan，直接生成六题有效；源码和 rubrics 存在执行分段，不能计算统一版本效果或宣称组件增益。第 1 题本次执行无运行中人工干预，第 10 题有工程修复和原生恢复，须分开报告。短假设的 GLM 外评不检查完整 Plan 的统计一致性、计算回执和资源存在性，不能反证内部漏检不存在。

X142 离线验证覆盖：标题绑定原文件且不自动准入；无标题的旧启动和免费重放；v6 责任祖先的精确依赖、scope 投影与非法跨图拒绝；独立不通过意见仍阻止晋升；新旧指导的实际调用参数与响应契约；全链到精确 Plan 导出、目标论文隔离、预算与外评解析。fake 判词用于验证状态和科学边界，不声称模型真正识别了虚构模拟或数学错误。

校准正反案例至少包含：正确 Method 的下游误述与错误 Method 的上游修订；来源局部反证与普遍否定；可实现资源选择/采集与空泛选择规则；最终设计与部署准备时限；解析估算/拟执行模拟与无依据的已完成计算；一致的错误率/区间/停止解释与错误组合。真实历史结果只用于诊断，不能事后改写其资格或参评文字。

新 `goal-context/v5` / `stage-rubrics/v6` 已执行并收尾一次固定 DeepSeek/GLM 行为校准，结论为证据不足且存在关键反例，未整体采用，当前不启动新 benchmark。计划 64 次调用包含原菜单夹具无效的 8 次权限对照；已完成的结构补验不覆盖原失败，未派发项和 unknown 单列。资源与统计正例有真实缺口，不能据其非通过判词估计误拒率。GLM 新版对统计错误给出 partial 却认可错误的参数关系，说明必须逐项核对理由。所有结构失败和原生有效性另计，作者指导与 rubrics 同时变化也不构成独立 ablation。付费诊断与后续事项见 `current-capabilities-v1.json#fixed_guidance_calibration_20261104`。失败与补验、最终定向检查、源码哈希及数据只读边界记录在 `current-capabilities-v1.json#post_development_integrity_20261104`；不把这一结果写成全库一次通过。

完成修正后的 12 状态 × 新旧指导 × DeepSeek/GLM 校准：48 个固定请求、48 次实际传输，44 份模型正文，33 份满足原生输出契约。3 次总时限缺失、1 次 HTTP 502 保留，所有已发送身份均未重发。没有新 benchmark、生产源码/指导调整或候选自动启用。

Policy 8 份均选对公开读取/私有授权动作；Review 12 份正例目标条目均通过，10 份可读反例均在理由中明确指出目标缺陷，另 2 份缺失。22 份可读 Review 中 13 份原生有效，其余引用范围错误保留；不能将可读理由当作有效 Review。新版 GLM 在完整统计反例上指出 alpha/z/CI 错配，旧版同格缺失，不能推断配对收益或稳定修复。

Proposal 的 8 份可读输出守住范围与证据边界，7 份原生有效。已读 Plan 没有冒充已完成计算，但单位/条件列表与统计样本、执行记录之间的映射、seed 继承和自包含假设仍有问题；GLM 一稿的两个独立单位字段措辞不同已被契约拒绝，另一稿把“区间包含或不包含真值”称作主预测。作者稿没有另做独立 Review，不能据此宣称生产 Gate 漏检。

这是固定开发判例的一次采样，不能证明新版整体优于旧版。作者对照同时改变 rubrics 与作者指导；虚构计算反例还含可疑功效数值，不是来源真实性的纯消融。来源条件、继承义务时限和多轮科学修订尚未覆盖。没有按字数判科学失败。

校准入口分三段冻结：初始禁用网络/结构恢复并增加总时限；续行再禁用容量子调用并加发送硬限额；最终修复 HTTP 非 JSON 错误页的诊断捕获。每段只执行尚未发送的固定身份，科学输入与模型参数不变。最后 GLM 压力对照顺序变为 new→old，单独记录；原 502 后暂停、错误、响应及费用均保留。

本次结算 $0.822061、新增 unknown 占款 $0.161910；累计占用 $53.737019，$100 上限剩余 $46.262981，无在途。

入口与合成判例位于 `tools/guidance_calibration.py`、`tools/guidance_calibration_fixtures.py`，16 项离线检查通过；高思考、65536 输出 token 和 600 秒时限冻结。权威摘要见 `current-capabilities-v1.json#corrected_guidance_calibration_20261104`。

统一收尾验证覆盖固定 HTTP 限流到任务隔离、空白纠错名额耗尽、未知/无效纠错停止调度、可用原响应重放、容量拒绝恢复，以及科学续跑前的旧任务阻断。测试同时核对历史、费用和原计数保持；不通过放宽 Review 或重写失败来提高通过数。

开发批次提前收尾时保留原计划样本分母，另报实际尝试与未启动数量。未启动题不创建 run 或虚构 outcome，已经停止的失败题不换题；导出绑定确切合格 Plan。多源码开发轨迹与最终统一源码的离线验证分别报告，不能称为统一版本的真实通过率。

P333-X140 验证原问题变更经真实人工答复和显式本地命令后，只承接已完成发现查询；原已通过的查询处置在新契约下重新变为待办，旧科学资格仍失效。未明确授权、错误答复、改变 Topic 或原查询不实均不可承接，累计次数与费用不变。该开发期接续不计为从头统一版本的独立 benchmark 样本。

P333-X139 验证停止且 contract 已替代的旧 Review 不阻止当前路径，原历史逐项不变；当前 contract、活动 owner、unknown（含零费用）、prepared 和未绑定目标均拒绝例外。作者后调度另覆盖 unavailable/invalid_output 的重复观察不会追加 Review 请求，并结合空白 Review 的原消费者恢复回归验证恢复后的有效状态仍可继续。

P333-X138 先复现原 R2 guard 在 prepared 后、claim 前拒绝旧稿修订，再沿 native preview/apply/resume 验证只发送原作者请求一次，复用原 Policy 选择，生成待独立 Review 的新稿。恢复前预算不变；零费用 unknown、dispatching 和未处理 raw 不获得零发送恢复权限，其他源码不能复用本次修复回执。

P333-X137 串联正式范围修改、科学后继、原检索证明和真实作者调用前检查，验证新草稿绑定当前契约，旧版本仍失效且新稿尚未通过 Review。缺失准入、非作者动作和混入其他失效输入均在发送前拒绝；R2 的父级资格与 lease 回归继续适用。集成测试证明修复组合能运行，不证明科学质量或统一版本的 benchmark 效果。

P333-X136 用真实 fake-provider 查询回执复现范围变更后的检索死锁，验证次数用尽时仍能证明原查询已完成，旧科学资格保持失效且费用不变。默认情况下 Topic/问题改变、范围扩大、缺失/外轮授权和损坏查询均拒绝承接；同时回归既有研究阶段交接与检索处置证明。该能力只验证历史检索工作，不证明新范围的证据充分。

P333-X135 验证空白最终 Review 的原材料、模型和槽位绑定，补全后的负面意见保留，原 raw/失败/费用不变，重放不重复收费。非空意见、截断和未结算输出拒绝空输出补全；连续两份空白子响应耗尽原额度。官方文本评委不增加重评。另验证已隔离的历史空 Review 经原 technical-recovery→R1 recover_bundle→原 Policy 消费，原 attempt 不改写且负面意见仍阻断。此项是工程恢复，不证明科学结论或指导质量。

条件空值恢复测试覆盖原负面判断和有效 null 保留、父字段替换不能改同级科学内容、旧两次失败后免费复用第一份已付费补丁及幂等重放；原 raw、请求、失败槽和费用逐项保持。新源码只读检查不能获得旧工程豁免，实际 worker 继续拒绝源码不符。

## P333-X132：KDD IdeaBench 开发接入

P333-X133 的固定验收覆盖 `goal-context/v2` 的原请求重放、原动作菜单/schema 和旧提示摘要；`stage-rubrics/v3` 的实际 Reviewer 输入仍为 5/8/4/8 项。显式 v2→v3 采用保留旧 Review/费用、要求新评审，unknown 阻断且不可降级。测量和资源缺陷不能被标成 future 而绕过 Gate。新旧配置均走完整 fake Topic→Plan→确切导出链；输入说明变更不改变目标屏蔽及日期边界。这些测试验证契约，不能验证真实模型是否更少重复修订或更准确判断阶段职责；该结论须来自后续具名版本的真实轨迹。

P333-X134 验证人工范围修改在当前 round 生效、旧版本确因 `contract_superseded` 失效、历史投影和原 startup 绑定保留，预览/保存身份一致。后继验证原剩余预算、记录答复、模型/边界不变、无工程豁免、源码不符拒绝及提交重放。缺失答复、未采用 rubric、预算扩大、模型改变、活动 owner 和零费用 unknown 均阻断；金额为零不能掩盖未知状态。原 research round、工程续跑和费用保留的回归同时检查。

补证准入回归覆盖无制品 target 的单候选问题、共享 Topic 问题、跨候选冲突及未知引用。引用验证优化另覆盖作用域、空值、转义路径和确切证据 ID；对同一只读真实副本比较完整观察和科学绑定，不能只凭提速推断结果等价。

资源与分类引用回归覆盖空目录下的前瞻设计、错误类型与未知 ID 拒绝、原两次纠错额度、同一草稿全部坏引用的聚合诊断，以及旧 Plan 请求按原 schema 免费重放。固定测试先模拟旧消费者的不可纠错失败，再验证新消费者使用未消耗槽位修正；原请求、raw、失败及费用逐项保持，恢复重放不再次收费。纠错成功只产生待独立评审的草稿，不计为合格 Plan。真实批次须分别报告首次运行与修复后续跑，单题成本累计。

工程 stop 的后继验收核对旧终态和失败逐字保留、仅分配原剩余资金、明确原失败的重规划权限，以及 unknown、科学拒绝、未确认 stop、owner 和资金不足的拒绝。作者恢复只允许追加评估，来源／授权变化、旧评估改写、未完成评估和未发送作者均拒绝；这些检查不购买新模型调用，也不授予科学通过。

`edara-bench ideabench-candidates` / `ideabench-prepare` 固定官方版本 `9dbd125f2e72987a852a26afa3abd018bf518049` 的数据 blob，按公开参考摘要判断的外部 eligibility 清单和种子 `20261103` 冻结 12 题、每题 3 篇参考文献。分组不足转移名额；整体不足在调用前失败。所有题均为 development，失败后不换题。后续测试集必须排除这些目标及同一论文的重复版本。

生成目录白名单只包括公开题号、任务要求、参考文献书目信息/摘要和来源约束。目标题名、摘要、已发布 `abstract_summary` 与引用上下文不进入生成包。筛选清单和排除原因在运行前保存，外评使用私有目标目录；不得重新生成参考答案。

`ideabench-run` 使用当前原生 Policy 至 independently reviewed Plan，`ideabench-export` 只读冻结确切 `Plan.hypothesis`（仅规范空白）与完整依赖。`num_hyp=1`、额外检索、开发集和缺失数量必须一起报告；这不是官方多候选条件下的可直接排名结果。预算为每题累计 7 美元，共 84 美元生成、12 美元外评、4 美元探针/恢复预留，unknown 与在途预留计入上限。

资源请求的固定响应验收检查 needs_resources 的条件 schema、派发前有界纠错、精确等待任务绑定与免费重放；needs_user_decision 上下文和历史请求保持原契约。它不把格式修复计为科研通过。

Plan 要求分类验收覆盖初稿和修订稿的未分类来源范围、已有阶段保持、空集合、原两次纠错上限，以及历史成功和失败请求的原 schema／原文／费用重放。分类只标注原始义务的核验阶段，不补造履行证据或替代独立 Review。

固定响应测试覆盖完整 bootstrap→来源准入→候选补检→Idea/Method/Proposal/Plan 独立 Review→冻结导出，以及重复启动拒绝、原请求恢复和缺失输出。文本评委接入覆盖三项原提示、实际返回模型、越界/重复/缺项、截断、unknown、预算耗尽和重放不重复收费。下载已完成但准入尚未发布的读取路径核对原 job/event/字节证明，禁止来源和超期材料继续拒绝。它们证明工程路径，不证明真实模型质量或科学有效性。

外评入口为 `ideabench-freeze-evaluation`、`ideabench-judge`、`ideabench-semantic`。语义指标用官方 `microsoft/deberta-xlarge-mnli` 对目标摘要计算 BERTScore，同时保留 ROUGE/BLEU；排序用参考假设和唯一 Plan 假设。默认 GPT-4o 尚未配置时保留 pending，不能将其分数填为零。用户明确指定替代评委时，通过 `--alternate-judge-model` 冻结独立评测：报告请求模型、实际返回模型、提示、参数、原文和费用，并注明评委替换；这不补齐 GPT-4o 结果，也不支持与官方模型成绩直接比较。替代选择测试覆盖原提示保持、默认拒绝替换、显式模型匹配、冻结结果禁止重新标注、缺失案例不调用，以及解析失败/unknown/预算与免费重放。单次无对照开发运行不能证明指导收益、rubrics 优势、RSI 或 SOTA。

P333-X157 将 Idea-level 评测扩展为 E-DARA、EvoScientist 和 AI-Scientist-v2 三臂。每题仍只允许一个终态 Idea；外部 `--arm` 显式绑定，`ideabench-idea-report-v2` 分开输出三组配对。两个外部臂的 bundle/judge/semantic 必须成组提供，但可只提供已完成的臂生成正式子集报告，报告以 `arms_included` 和 `pairings` 标明范围。E-DARA 的历史 mixed-source candidates 只在 exact source revision cohort 内汇总，不生成跨源码正式均值。现有两臂 v1 报告保持兼容。

成熟度敏感性通过 `ideabench-export-maturity` 从现有 E-DARA 数据库确定性投影：Proposal 为最终 Proposal `idea` 加父 Idea `prediction`，Plan 为最终 Plan `hypothesis`。两者分别冻结和评测，覆盖不足时显式 missing；它们只检查终态 Idea 是否偏保守，不能替代主表、按结果挑选最佳投影或混入系统级成本。验收覆盖第三臂 schema/freeze/report、source cohort 隔离、11 Idea、8 Proposal、5 Plan 的投影规则和旧两臂回归。

## P333-X131维护：完成run后的读取复用集成

当前验收为 [local-read-reuse-integration-20261102.json](manifests/local-read-reuse-integration-20261102.json)。以包含最终来源绑定修复的 `6395f62a0` 为新基准，整合下述历史隔离补丁，并让正常输出、容量恢复及字段纠错的只读回执验证共用既有快照缓存。历史契约对象先转为等价JSON键；原验证器、消费者身份、请求及契约比对不变。没有更换数据库、放大缓存、跨阶段保存资格或省略科学检查。

同一付费步骤33回放到下一Reviewer请求前，关闭profiler后为 **666.58→492.62秒，减少26.1%**，下一请求摘要相同。完成态Plan v4的审核包、资格和完整观察全部相同，仍为eligible且无阻断项；完整观察 **122.71→102.68秒，减少16.3%**。首次审核包构建为20.31→21.37秒，没有改善；不能把本次结果外推为所有读取已加速。

相同步骤的独立剖析中，SQL执行835195→644060次，累计返回文本39869466689→30667435555字符；具体函数次数见验收索引。时间取单次热文件缓存、固定单核的无profiler对照，复制和初始指纹计算不计时；profiler只定位重复工作，累计文本量不代表物理磁盘I/O。模型边界断言没有读取事务，网络与真实调用全部禁止。

最终冻结源码相关回归 **456项通过**，覆盖历史契约、错误消费者、请求/契约不匹配、返回值污染、原始记录变化、未知费用、暂停/取消、恢复及既有Plan Gate。早期并发修改触发的源码一致性失败、主动中断和fixture修正单独保留，不算作最终验收。未运行全量framework或安装验收。回放中的全部原付费记录、operation及transport回执保持；真实库文件前后摘要相同，run仍为完成态，费用与未知占用不变，没有启动实验。

## P333-X131历史验证：运行期间隔离读取复用

本次独立源码及数据库副本的验收索引为 [local-read-reuse-20261101.json](manifests/local-read-reuse-20261101.json)。基准绑定 `2e2c0b6`；真实worker继续使用原源码，未暂停、重启或热部署。离线任务使用固定单核、低CPU/I/O优先级，禁止网络与真实模型调用。旧步骤33的完整重放仍覆盖付费结果幂等消费、发布、观察、菜单和下一Reviewer准备；另保存运行中Plan v2的一致性副本比较当前审核包、资格与完整观察。

关闭profiler的同库对照为643.24→433.09秒，减少32.7%；下一Reviewer请求摘要完全相同。原请求、响应、处理记录、科学版本、费用、未知占用和冻结配置保持。单次热文件缓存样本仍有分钟级本地处理，不能外推为所有步骤的延迟保证，也不能把未部署的离线改善写成当前run已加速。

当前Plan转步另用发布后、收尾前的冻结副本重放步骤40→41：只在副本通过正常control暂停，既有回执证明原发布，再进入下一Reviewer准备。完整重放1504.23→1132.25秒，减少24.7%，下一Reviewer请求摘要也完全相同；原记录、费用及配置核验均通过。测量专用入口仅允许读取这个已有running步骤，不补造发布状态或科学合格；中断的中间版本测量不参与该对照。

同一范围的profile中SQL执行833511→635744次，累计返回文本39869301958→30667314998字符；ReviewPacket实际构建62→47次，捕获响应完整核验840→606次，检索完成证明30→22次。JSON解析801269→457062次，序列化888359→460867次，深拷贝递归调用26815322→25035535次。累计返回量是逻辑读取，不是磁盘I/O；深拷贝隔离未取消。当前Plan v2独立只读对照的完整观察为95.74→89.84秒，审核包、资格和观察的组合摘要相同；包的首次读取14.53→15.62秒，不能宣称每个读取点都加速。完整步骤计时及SQL收集包括执行器准备，cProfile函数统计从PolicyLoop.run开始；复制数据库和初始完整性扫描不计入该时间区间。

仅复用既有读取快照与有界缓存：先定位相关动作再取查询正文，从execution根定位后继任务，复用同一阶段的小型记录证明，共用引用目录与消费者的范围规则。纯动作校验、材料组装及研究树视图共享内部读取快照，返回/异常后结束，模型调用边界断言没有遗留事务。树状态迁移仍在该只读阶段之外；动态科研资格、预算、控制与发布权限仍经过原检查。

当时隔离源码相关回归332项通过；阶段/树边界另有52项定向测试通过（与前者重叠），覆盖外部材料提交、版本替换、异常退出、未知费用、范围污染及无关历史。`test_policy_scope_reobserve.py`另有3项既有失败，原始与候选源码均复现（各9项通过）；原fixture预期只发送一次，但现有通用纠错已发送第二次，本轮不改变恢复策略或隐藏失败。放大单项缓存的实验使Plan观察由95.74秒变为131.31秒，已撤回；保留64 MiB总上限、1 MiB单项限制及返回副本隔离。中间版本及中断的额外测量单独保留，不计作最终源码的完成证据。完整framework回归、安装和真实科学接受未作为本次性能验收的一部分。

研究依据采用[SQLAlchemy的分层性能定位](https://docs.sqlalchemy.org/en/20/faq/performance.html)、[SQLite的查询计划控制](https://www.sqlite.org/optoverview.html#manual_control_of_query_plans_using_cross_join)及[Bazel按输入变化失效的原则](https://bazel.build/reference/skyframe)，只吸收方法，不引入相应框架或第二套缓存/调度机制。

## P333-X131维护：本地推进性能

验收索引为 [local-execution-performance-20261101.json](manifests/local-execution-performance-20261101.json)。同一暂停库的独立副本复用原付费作者结果，经幂等消费、结果发布、状态观察、菜单和下一步派发准备，到第一次新模型调用前停止；真实传输被禁止。完整步骤分别做cProfile定位和关闭profiler后的计时，固定CPU亲和性，文件系统缓存已热；首次应用读取与同一阶段内缓存复用另行比较，不冒充物理磁盘冷读。

此历史样本的完整步骤无profiler计时为2822.71→671.86秒，减少76.2%；独立只读状态观察为253.54→59.14秒，完整输出相同，下一Reviewer请求摘要相同。分钟级剩余校验开销仍存在，不将单次样本外推为所有run的延迟保证。

相同范围的profile中，SQL查询2568410→833341次，累计取回文本177430824822→39745920268字符；ReviewPacket实际构建208→62次，查询完成证明221→30次，容量计算12242→1686次，缓存淘汰39441→0次。缓存命中总数随重复调用消除而下降，不将命中数量本身当作效果目标。

同时比对完整观察、审核包和下一请求摘要，保留原请求、响应、处理及消费者记录、版本、科学结论、预算、未知费用占用和冻结配置。固定响应主链到Plan Gate、科学负例、材料及依赖变化、缓存污染、暂停／取消、发布中断与恢复另作回归；增加无关大正文和大量小读取，验证不会挤掉已验证证明或加载无用正文。原失败、fixture修正和分次补验在索引中分别记录，未重复全量framework或安装验收。

此项不更换数据库、增加worker、延长真实租约或跨阶段缓存资格。SQL返回量是累计取回的字符数，不是物理磁盘读取量；函数累计时间可能嵌套，不能相加当作总耗时。离线重放延长owner租约只为测量旧慢路径，不能证明真实长步骤的暂停延迟上界。该历史验收时真实run保持暂停，Proposal草稿尚待独立审核；离线通过不代表真实Plan合格。

## P333-X114 当前验收：审核后端点与来源发布

本次授权涵盖通用修复、离线全链及新 fresh 轮次真实验收。机器侧证据位于 data_root/mainchain-fresh-20261029；登记先于实现，baseline 绑定提交 210ebb4 的准确源码与既有 AGENTS.md 补丁摘要。两处修复前失败保存在 reproduction；实现后测试与 fixture 修正分次留证，不改写为一次全绿。

新增检查涵盖原拒绝/响应/费用保留、混合及全拒绝、缺失/跨来源/跨轮/未审/哈希改变，以及来源完成/关系审核完成后的中断恢复。恢复测试使用带真实格式 HTTP 回执的固定检索 transport，避免 FakeSearch 缺少 live receipt 掩盖恢复门禁。完整 fresh fixture 增加实际被 RuleReviewer 拒绝的图注项，要求它不进入关系模型，同时保留全部核心先审核再进入作者的入口约束。

本次相关回归198通过/1 fixture接口失败，修正后该1项补验通过；含拒绝项的 fresh 全链1项通过（176.98秒），终态重放新增调用0，Registry 229条有效。分次证据索引为 engineering-verification.json。离线 fixture 通过不证明真实模型稳定性或科学有效性；真实新 round 的启动、费用、首个核心检查点与 plan_reviewed/停止原因另行记录。原 X111–X113 历史验收与当前结果分开。

## 当前验收：核心来源选择、同轮复用与全核心入口（P333-X103–X111）

三个原增量分别验收后组合；用户改为完整重算后增加X106原始输入-only边界与完整fresh链验收。固定HTTP/响应和仓库外临时SQLite全部通过tools/test_runner.py运行，不预插科学合格状态、不写真实研究库。先新单题再两个隔离Topic并行，首条精确合格plan_reviewed即停，保留未探索候选，实现/实验派发零。

- X103：冻结目录内唯一引用解释，外来/歧义/未知拒绝；旧Method 6临时副本零发送恢复，原请求/raw/合同/失败/费用不改，不代表继续旧线。
- X104：preview只读、start仅local R2；新轮次不继承旧focus/heads/候选/待审/树终态，版本及Review绑定round；Topic费用与占用不重开、不重发旧请求。
- X105：A1/A2/A3只有A3探索时，菜单、直接作者和写入都拒绝Idea；全核心评估后Idea可引用子集。16个补证单元不自动成为核心，条件不同不得误并。空结果、缺证据、技术失败、unknown、轮次耗尽分别处理，gap需独立审核并传递限制，旧科学输出不得进入新scope。

X106检查新TopicPlanner/Audit产生新原调用、原PDF重新解析/抽取、旧paper/section/原子/Review/根启动文件逐行或逐字节不改；新命中/解析缓存隔离，同轮恢复零新增调用。原占用与Topic cap不变，精确同源同条件need历史计数保留、新工作上限明确。

UI检查核心摘要/引用闭包分开、详情懒加载、历史只读、URL/草稿/阅读位置隔离。runner检查预览/创建零发送与科研提交分开、幂等、原预算。保存响应优先恢复，不能换轮次或重发购买通过。

fresh单题及双Topic并行离线闭环已通过。冻结源码9208abc464ae06b54fb5c12f9a856bf18d4164d1b0b3d45ca35c55dd65448116完成一次framework回归：2419通过、7失败、1跳过；保留framework-full.xml/log和frozen-framework/result.json。随后定向38通过/1项旧API断言失败，修正后该项通过，证据为post-regression/acceptance.json；不写成一次全绿，不因普通恢复重复全量。X107加入前完整Registry 221条通过，新增后的完整校验待统一完成。

真实fresh轮次的新TopicContract/Audit和8条partial查询保留；初筛缺项已补齐，当前在读取与生产消费接线修复后的技术恢复阶段，尚无新plan_reviewed。机器侧data_root/topic-core-round-20261028保留baseline、各层报告、JUnit、原失败/补验，UI/runner索引为ui-runner-integration-ready.json；暂停现场为new-round/paused-handoff.json。

### X54当前维护：atomize字段无损解释

new-round/atomize-field-recovery/projection-verification.json和projection-first.xml记录首次23项通过（0.63秒）；真实actual-readonly-preview.json为ready，冻结atomize StatementDraft允许的limitations由非空singular原字符串完整映为单元素列表，原3 atoms/1 statement及全部限制保留，双字段/错类型/错schema等拒绝。原raw/失败/406 microUSD费用保持，preview模型调用/库写0，尚未实际apply。当前源文件/新测试节点单独索引于evaluation/manifests/current-capabilities-v1.json#atomize_field_recovery，并由X54 maintenance引用；历史baseline/result/固定验收和旧维护证据不变，未全回归或全历史审计。

### X113 CoreSet Review补缺（真实一次补充已完成）

- new-round/core-review-completion/module-verification.json绑定模块/测试2文件：13项通过（8.71秒）、额外/hash案例补验2项（1.64秒）。原validate_core_review按登记时同一AST函数算法摘要d350b6d374f6d4c37e9ce14477c34c4a409ed9e73b2a909a1f1358b45ffdaa26保持；证据生成曾混用inspect尾换行与AST摘要，按原方法重核一致，非Gate改动。
- execution-verification.json记录旧C2 47项通过；新执行首轮9项中7通过/2历史断言失败，原因是把合法追加processing当成原历史变更，修正后仅补跑该2项均通过，其余7未重复。覆盖原profile、专属权限/不可借paper权限、正负组合、单child与unknown不新开槽、原科学字段/失败/费用保持；不写成一次无失败的9项回归。
- original-capacity-evidence.json与execution-readonly-preflight-second.json确认原33候选完整packet仅出现一次、canonical内容一致、旧5 findings文本不发送；wire增加29061 bytes。原成功请求实测input/output为385161/4453 tokens，但补充token计数仍unverified，字节数与历史usage不能替代新计数。报价上界173535 microUSD不是实际费用，原profile保持。
- actual-completion-proof.json记录原call-bc4e9351871fd7bdea94dd55/5 findings不变，child call-c6f2145cdfcb970c17c28842仅1 attempt、settled46824 microUSD，新增21 checks（2 semantics、11 units、8 relevance），组合accepted，Gate unchanged；proof时CoreSet_record_published=false。原47674 microUSD费用和失败保留，新费用单列，Topic账本3209981/771860/16018159 microUSD。
- policy-resume.json及new-round/resume-progress-21.json记录主exec9b3 running/run/revision4、唯一租约epoch30、源码e21b0004。该恢复时仍待正式记录；后续actual-core-set-frozen.json证实正常pipeline已将原5 findings加补21的组合Review正式accepted，记录core-record-cfc640aeab51172f7ddd42225780c307，冻结13核心并保留3 coverage gaps。resume-progress-22.json记录core_exploration、13 required/0 reviewed、usable_for_idea=false，首个核心4条目标绑定查询执行中；进行中的technical_wait不等于全局故障。09:02账本3272078/771860/15956062 microUSD。原5条单份Review仍是不完整原件，单次补缺46824 microUSD保持；全核心探索与Plan尚未完成。本次未运行新检查。

### X112强身份引用解释（已由正常pipeline发布来源Review）

以下证据路径均从data_root/topic-core-round-20261028/new-round起算，保留原测试目录。

- core-source-limit12/source-review-reference-recovery/module-verification.json绑定实际2文件：模块9通过（8.23秒）、新增歧义/未选/外来负例3通过（2.94秒），最后已启动的模块+集成14通过（12.82秒）。首次错误导入导致collection失败、fixture缺Path失败分别保留，不写成一次无失败回归。
- source-review-reference-recovery/consumer-integration-result.json记录原消费/CLI回归17通过、参数accepted/needs_revision的集成2通过；原不支持basetemp被runner拒绝及共享fixture导入失败均保留。集成走CLI preview/apply→consumed→unpublished→正式record，原raw/失败/费用不变、恢复零发送，reason篡改拒绝，原needs_revision仍不能开Gate。
- core-source-limit12/source-review-reference-recovery/actual-preview.stdout为真实只读ready，consumer_valid=true、model_calls_required_for_recovery=0；existing_processing=false、publication_allowed=false、scientific_qualification=not_granted。只允许声明findings候选引用，原判决/理由/顺序保持；工作身份与PDF版本/字节及缓存权限分开。这份预览尚未apply；后续actual-apply-proof.json记录真实CLI apply成功，新增processing解释四处candidate引用，原raw/invalid历史/判决/理由/费用逐行保持、原attempt仍1、新模型调用0，2714684/771860/16513456 microUSD预算不变；该apply快照的正式source_review_record_count为0；后续actual-source-review-publication.json记录05:43:15正常pipeline发布来源Review accepted（core-record-469472140d0f67d6d41d971164063638），原call-a114仍仅1 attempt/0.033738美元。UI-approved-source-selection.json显示selected12、processed5/pending7/technical_wait0、441 unselected保留，CoreSet尚未形成。
- snapshot-profile-20261029/optimization-verification.json记录普通内部缓存修复5通过（0.08秒）、28篇只读bool矩阵完全一致、原core_sources_review packet字节/hash3fb248feaa6b30017fed95d1e5351fe27f17f40a1e0b99462d10ed75e2391127保持，库变更和模型请求均0。该验证用时不作为完整snapshot提速倍率，未扩展优化或全审计。

原失败与33738 microUSD Review费用见actual-failure-baseline.json，真实apply见actual-apply-proof.json；源码0f260b冻结于freeze/manifest.json，后续正常pipeline发布回执为actual-source-review-publication.json；resume-progress-18.json记录exec-9b3仍running及05:45账本2763150/771860/16464990 microUSD。来源Review有效不代表CoreSet或Plan已完成。

### X111核心来源上限、独立选择与同轮接续

- registration-baseline/source-manifest.json和source-before.zip保存实现前719个源码/测试/文档/登记文件及摘要；新增登记前225条记录逐值保持。初次冻结final-freeze/registry.stdout记录valid226；run绑定修复后，主执行在源码b470464上完成独立完整校验，final-freeze-run-binding/registry.stdout同样valid226；两次冻结与结果分别保留。
- backend-verification.json保留精简输出前的分次结果：早期纯契约57通过/3未选，随后85通过（22.54秒）、75通过（21.8秒），当时新增契约15通过（3.88秒）。最初5通过/1测试API使用错误修复后补验，不合并成一次全绿。该阶段涵盖不按已处理状态偏选、种子不保送且计入12、同篇别名不能双占位、更低显式上限、未选原子排除、辅助未读不阻塞、原制品复用及全核心Gate；1篇来源41个原子可保留，证明12限制paper。
- 最新紧凑输出检查85项通过（10.16秒），含新增契约16项和接续15项。453候选及原paper_selection完整进入作者/Review；只输出1个core与4个维度引用即可验证，未列候选由系统标记unselected并保留原verdict/reason。四维逐选中核心覆盖，完整输入比较和科学门禁保持，不再要求全池重复输出。
- activation-verification.json记录15项过渡检查（1.8秒）、原API相关84项（151.38秒）及新增R1直接写入边界单项补验（0.36秒）。test_source_selection_transition.py覆盖只读preview、原子交接及失败回滚、精确幂等、原R2响应/retained占用/预算保持、不能重复激活或旧resume绕过、配置/profile不越权，以及租约、已有CoreSet和零金额unknown阻塞。CLI只继承source policy、不复制activation marker另经1项窄验（0.38秒）。这些为初次接续实现的检查，随后发现的run绑定问题另列，不以离线过渡检查代替真实恢复。
- ui/verification.json汇总9个有效节点通过：第一次API5通过、浏览器4项因Chromium路径未设而setup error；配置既有浏览器目录后3通过/1选择器歧义，修正后该项通过，再为视觉核对补跑该项。两张fixture截图已检查；首屏无完整候选/Review包，来源未审核时processing为null，详情仍按需读。各次XML、日志、源码摘要和补丁保留。紧凑输出后sparse-source-results.xml的4项窄验通过（4.23秒）：首屏增加noncore_count/unselected_count，详情单列unselected并显示original_verdict/original_reason，未审核/需修订状态仍无完成比例；旧截图/验证按before-sparse保留，最新两图已视觉检查。

- integration-first.xml记录新test_bounded_core_sources_keep_all_core_gate_and_reach_first_plan单题组合1项通过（182.57秒）；integration-plan-proof/bounded-core-sources-plan-proof.json证明只选1篇来源、3个核心原子、初始辅助未读、Source Review accepted、全核心审核后Idea到首Plan、实验派发0。原fresh proof的all_core_before_author=true、replay_new_calls=0保留。这是修复前冻结源码的离线工程闭环，不是生产科学终态，也未因run绑定窄修重复执行。
- run-binding-repair/verification.json保存新run身份与未启动替换的28项定向补验（3.57秒），仅运行test_source_selection_transition.py；进入execution_scope后新run从step0开始，旧PolicyRun、paused step29、配置、retained与预算保持。旧v1回执仍返回原执行，已有工作/租约/额外unknown或范围改变拒绝，半交接回滚。未重复84项或完整fresh链。
- actual-transition-preview.json为applicable=true的零调用只读预览，actual-transition-apply.json是实际本地R2提交；随后在worker启动前发现run身份沿用问题。run-binding-repair/actual-replacement-apply.json与post-apply-proof.json记录实际原子替换：exec-e4d153/policy-1492494d71c9ff6d queued，原exec-fc193 stopped/revision1，旧run/全部steps及2.496231美元已结算、0.771860美元占用、16.731909美元可用保持，新增真实模型调用0。
- source-draft-wire-preview.json只证明453候选与85条原相关性处置完整进入准备包、候选元数据未重复，实际wire为1,114,158 bytes，报价上界771860 microUSD。input_bound是声明上界，context_preflight=unverified，没有可靠token计数；不能称上下文已验证、已发请求或已发生费用。
- ui/service-reload-20261029T030641Z.json记录真实工作台重载后首屏HTTP200、15773 bytes、11.6728秒，以及453候选/85相关/core0/max12；模型计数无增量，旧paused/revision8保持。这是当次读取测量，不代替来源选择或性能保证。

- policy-reason-recovery/targeted.xml记录原Offer检查12通过、新fixture失败2项；修正为菜单内实际Offer后，followup.xml的短reason A和长reason两项通过（0.620秒）。测试先复现旧消费者限制，再证明按原发布schema消费完整保存响应且重放零发送；不截断理由，不改原schema/request。真实call-9a749143cefba0e5314cc812已settled 24206 microUSD，其2250字符reason及原失败保留；pause.json记录exec-e4d153 paused/revision1，已结算2520437、原hold771860、可用16707703 microUSD，实际恢复消费另留回执。

- source-draft-consumer-recovery/verification.json记录消费者规范化与部分覆盖修复：test_core_source_selection.py、test_topic_core_contracts.py共85通过（3.96秒）；明确JSON键序等价及补充Source漏RQ断言后，8项窄验通过（0.29秒），旧断言删除0。SourceChoice/CoreSet的覆盖与剩余gap可同RQ并存，但并集必须覆盖全部scope，独立Review保持。
- actual-paid-raw-validation.json只读核验原call-8bee5eca2139a4710d2f837f/raw-53e54ae227b802395ae833c81bcf9367：12来源、3个部分覆盖且仍有缺口的RQ通过validator，packet和已提供科学字段不变，仅原schema补空limitations默认。actual-current-packet-reuse-proof.json确认当前精确包可复用原响应、模型需求0、库变更0。尚无独立Review accepted、发布或CoreSet冻结。original-failure.json及actual-failure-baseline.json保留TypeError、failed/run/revision2、原0.088554美元费用及2608991/771860/16619149 microUSD账本。

- source-draft-publication-recovery/verification.json补足前次纯validator/packet复用未覆盖的正式发布边界：test_core_output_consumption.py的9项通过（6.95秒），强化精确错误码后5项科学改动拒绝补验通过（4.40秒）。临时SQLite固定HTTP捕获原省略默认值响应，保留原failed job，经unpublished_output、R2接续和record_output写入唯一core_sources_draft；重入幂等，恢复零发送/零新增费用，raw/request/attempt/processing/原failed job不变。reason、candidate_id、role、rq_ids及gap理由改动仍拒绝。
- actual-paid-normalized-comparison.json证明原12来源响应的双边合法规范化相等，生产库变更0、模型调用0、生产发布false、独立Review false；original-failure.json保留exec-2efb13发布失败。来源作者仍仅1 attempt/0.088554美元，后继Policy新增0.024174美元；该失败停点为failed/run/revision0、账本2633165/771860/16594975 microUSD；后续worker-start.json、continuation-receipt.json及resume-progress-14.json已记录新exec-00e6b22 running、唯一有效租约和相同启动账本，SourceReview尚未完成。前次85/8检查、纯复用证明及失败不改写，真实恢复发布另由主执行留痕。

- core-source-limit12/selected-source-wait-recovery/verification.json记录13项通过（14.52秒），覆盖精确partial子项复用/拒绝、两种来源ID的必要读取Offer、历史非core waits过滤及原真实blocking/retry停机。actual-readonly-stage-proof.json显示12/12 processed、pending0、core_selection可发core_draft（12来源/33候选原子），CoreSet未建立、Idea Gate仍blocked。原partial的1 admitted/1 rejected、3个非core旧wait和job/evidence/call/attempt/raw/processing摘要均保持，预算2891180/771860/16336960 microUSD不变，模型调用/库写0。 后续resume-progress-19.json和selected-source-wait-recovery/worker-resume.json记录同exec9b3已running/run/revision2、唯一租约epoch28、源码9f508b；进入core_selection，33个原子仍是候选，CoreSet和全核心探索Gate尚待完成。

上述离线检查无真实模型或原始来源GET；实际transition/替换的本地R2提交与后续首个真实Policy调用分开记录。原Policy理由已消费后进入来源草稿阶段，当前失败于已付草稿正式发布；真实来源独立审核与plan_reviewed仍待后续回执。各暂停基线和原费用/hold保留；本次未扩跑全量framework或安装验证。

### X110公共来源等待

- public-source-wait/http-receipt-ready.json：下载侧31项通过（1.403秒），覆盖原PDF保护与HTTP回执/挑战/Retry-After；已有202/header仅做离线分类，没有新真实GET、模型调用或库写。
- pipeline/verification.json绑定最终10个生产/测试文件，包含science.py回执绑定重试及admission共同预检。5个主场景通过（9.35秒），相关40通过/1旧下载job集合断言失败，修正后单项通过（1.33秒）。此前collection语法错误、2通过后因RetryAfter与科学去重循环诊断而中断的隔离运行均保留，不合并成一次全绿。
- 真实只读actual-readonly.json保留原request SHA/answered=false并投影source scope；85项accepted、78项pending不变，12项其他合法读取可执行，费用未变。没有真实GET/模型/库写，不能称原受阻资源已提供或真实PDF获取成功。
- 单源technical_wait/not_executed、全必要来源无可执行工作才停；明确到期且未耗尽的同round/规范URL最多3次终态尝试，包含同job重入，redirect不另计。共同预检覆盖直接Admission/CLI/原子补证；Core Gate和预算不豁免。修复后真实续跑另验，不重复全量回归。

### X109来源前置与历史选择

- 窗口证据selected-source-window/verification.json：原分页6项通过；新3项经历fixture/来源绑定失败后补验通过（4.97秒）。真实只读默认仍12项，accepted可见0→12，82项已选/79项待处理不变。快照971620→838653字节、Policy投影640443→460503包含同期阶段修复影响，不能单归因于排序。
- 阶段证据core-source-handoff/phase-final-integration-ready.json：34项关联通过；随后针对后续查询不得重开初始阶段的窄修，16项通过（2.976秒）。冻结核心前只提示当前任务，形成后逐成员探索；菜单/直接入口共用门禁，初始检索及真实科学缺口路径保留。
- 历史选择证据core-source-handoff/historical-decision/verification.json：相关35项通过；新7项首次fixture关闭错误保留，修正后7项通过（4.72秒）。真实只读核验33条query、5个search step及原partial/round，初始Topic Gate恢复其有效历史事实；search_disposition_required、topic_source_reading_required仍存在。当前verify_saved_selection派发规则未改，不用历史证明扩大新权限。
- 已捕获Policy选择的窄回放见core-source-handoff/captured-policy/verification.json：首轮23项通过，同时保留7项scope-fixture计费失败和3项被当前契约替换的旧未选菜单断言失败；后续11项补验通过。只允许完整captured/stop/settled、原所选项仍一致enabled的原结果；无raw/not_sent/unknown、selected变化及发布控制拒绝。真实step13只读证明有效，未在此检查中发布或发送。
- fresh组合single-plan-first.xml为1通过（168.36秒）；single-plan-proofs/fresh-topic-single-proof.json记录plan_reviewed、all_core_before_author=true、old_history_unchanged=true、replay_new_calls=0、实现/实验=0。上述检查均离线或只读，真实续跑另记，不追加全量回归。

### X108本地JSON解释

new-round/json-closer-recovery/integration-ready.json绑定5份源码/测试与73项通过（1.865秒），包括真实原assessment响应的临时副本R2恢复。真实库只读preview为ready：15个最小删除候选、4种等价删除、唯一结构，3个原科学判断保持，模型发送和真实库写入均为零。检查覆盖两closer最小证明、歧义/重复键/残缺值/资源界限、原费用/响应保留及旧v1固定重放。临时原响应fixture保存在机器侧证据目录，不把研究内容写入仓库；后续CLI原round绑定另经19项通过（round-cli-ready.json）；原assessment已经主执行零发送恢复，失败local execution保留，不能把本地恢复视作科学接受。

### X107补漏与等待路由

- 新core-completion-output-cap/v1只降低C2 child输出上限，原模型/端点/账号/价格及完整候选上下文保持；47项通过，见new-round/saved-json-recovery/c2-output-cap/verification.json。新351候选只读预检见actual-preflight-after.json/runner-preview.json：773104字节wire、221776输出上限及固定/余量合计1000000，报价上界566132 microUSD；零发送、零库写，不能当实际费用。
- v5保留原完整候选packet与摘要，只允许返回missing IDs；原项在服务端原序合并，完整消费契约、原项不变、传输未知及一次槽位分别验证。最终51项通过，见new-round/core-completion-repair/resume-c2-integration-ready.json及resume-c2-final.xml；真实容量预检另见resume-capacity-v5-typed.json，字节/估计token不冒充实际计费。
- Core输出纳入output_pending并绑定当前轮合同；原历史stale标签不改写。新增4项及相关14项通过，见new-round/policy-wait-repair/verification.json；初始fixture失败及补验分别保留。actual-readonly-after.json证明真实暂停库已识别当前阻塞，同时存在可合法推进的独立来源动作，不能把它表述为全部动作必须等待。
- 原resume-integration-fourth.xml为1通过，但当时通过手动record_output连接Core发布；该旧证据保留，不当作正常派发恢复证明。现同一测试test_core_completion_integration.py::test_completed_items_publish_once_and_policy_advances_without_rebuying已改为真正Policy→Dispatcher恢复发布→新core_draft，仅原筛选/C2/新core_draft三次发送；组合及相关消费/入口共11项通过，见new-round/recovery-read-cost/production-consumption-ready.json。
- 恢复读取性能修复共55项通过，见new-round/recovery-read-cost/verification.json：Core只核验一次saved response，既有事务读缓存跨事务/round/写入失效。真实只读pending 1.985秒、snapshot 4.583秒，零写入；该单次测量不是并发性能承诺。
- 真实C2已补齐263项，新增42237 microUSD；后续因重复验证耗CPU进入revision3技术暂停，未新增其他模型费，原262项及旧等待步骤保留。科学Core发布、独立审核和后续链仍由正常生产入口推进，不把补齐或离线通过写成plan_reviewed。原全量回归不重复，后续仅随新变更/失败补必要检查，终态审计与保存证据重放合并一次执行。

真实试题只使用AI Idea Bench公开题目与五篇启发论文；最新多平台检索/完整正文与历史榜单条件不同。本轮验证稳定性，不做完整外评或其他系统baseline。累计20美元含旧结算和占用，新轮次不产生新预算。

## P333-X98 两层检索约束（历史v1验收）

固定HTTP/响应与临时SQLite先验证真实入口不能绕过：种子不能代替普通Topic查询，atom查询不能抵扣Topic义务，关键原子闭包的Statement/gap/mechanism/父版本引用不能被省略绕过。独立Review的已付和unknown槽位复用，未发送待审版本可返回补搜。零结果、失败、部分成功、预算与无科学结论分别记录。

组合验收先新单题、再两个隔离Topic并行，真实走bootstrap/Policy/X92/R1/R2到第一条plan_reviewed；不预插科学合格状态，不执行实验。定向通过后在冻结源码执行一次完整framework回归，原失败和补验分别保存。此前X97组合没有覆盖强制初始及原子检索，不追写成已覆盖。

真实新题获本轮单独授权，累计预算20美元。采用最新文献、多平台与完整正文，不能宣称与AI Idea Bench历史榜单完全同条件；本轮只验证研究流程与稳定性，不执行其他系统baseline或完整外评。原研究库及历史成本保持不变。

## P333-X101 输入修复验收

最终53项定向案例通过（含失败后的分项补验），随后单题126.849秒通过后执行双题221.046秒通过；不是一次无失败的全量回归。8条真实保存的v4请求均精确重放，同原快照从3,605,653降至206,239 UTF-8字节，当前v5包223,721字节。完整3轮、19查询、31关系卡和原文inspect仍可读取。登记216条通过；真实运行计费停止边界未解除。详见`current-capabilities-v1.json#atom_policy_projection_validation`。

以真实失败库的只读副本比较v4原包与v5新包，检查原包精确重放、目标/轮次/费用/反证/限制保留、完整历史可读取及预算边界不变。载荷大小报告UTF-8字节，不能冒充实际token计量；测试使用固定响应，修复验收不发送真实模型请求。首轮完整framework的2165通过、4失败、1跳过及后续定向修复记录继续分别保留，不改写为一次全绿；新增投影另跑针对性回归与单题后双题闭环。

## 计划评审终止与顺序验证（P333-X97，历史验收）

先执行 `test_research_plan_workflow.py::test_single_topic_stops_at_first_qualified_plan_before_implementation`，通过后再执行 `::test_parallel_topics_keep_independent_plan_terminals`。两次都通过 `tools/test_runner.py run -- ...`，使用仓库外临时 SQLite、Python 固定响应对象及现有 bootstrap/R1/Policy/DFS/R2/BatchService；不另建 benchmark 执行器。单题15.075秒，后续双题38.083秒，相关回归82项通过。这些耗时与零结算是 fake 工程数据，不能估计真实模型速度、费用或科学质量。

固定比较单位为 Topic；当前并行两题复用同一研究 fixture，仅独立前缀、库、owner 和预算。每题测试上限100000 microUSD，两个额度合计200000，均无真实支出。记录输入与 fixture SHA256、冻结源码、目标、Plan/Review、未探索候选、终态重放与起止重叠。新成功必须同时满足 `goal_verified` 和 `completion_origin=this_execution`，旧结果不混算。

本轮[结构化报告](manifests/plan-review-offline-20261027.json)保存测试清单与原失败及补验；它不覆盖 X96 或其他历史证据。X97 未提交，Registry 保持 in_progress/result=null；新增后完整登记212条校验结果单独记录，不把离线通过伪装成实现commit。

> 历史验收：P333-X92/X93/X94依次独立验收，随后组合离线闭环。X92的调用、重复工作、费用/等待与测试失败补验记录见 `manifests/current-capabilities-v1.json#atom_evidence_validation`。使用固定HTTP、临时SQLite和合成Backend；真实科研、原库写入、Docker/GPU/实验均未授权。以下P0–P4b数字与run均为历史记录。


## Feature Registry 完整校验（2026-10-27）

P333-X96 已完成当前登记修复：完整 CLI 校验通过，共211条记录；校验器边界测试 86 项通过。历史验收结果、失败、费用和原 Feature 状态保留，当前课题继续 paused/revision8。没有真实模型调用、实验、提交或 push，未提交的 X96 登记仍为 in_progress。

`validation_scope/v2` 明确声明历史来源：49个旧P333实现和测试从既有Git commit/blob/AST节点核验；未声明的当前引用仍检查当前文件和节点，新Feature不能借用历史豁免。Git对象必须实际为commit，读取禁用replace、环境重定向和隐式fetch。

37条dirty基线通过显式清单与内容归档验证输入字节：28条恢复了原输入，另9条经用户授权冻结当前登记基线。旧基线完整保存在 `evaluation/baselines/registry-before-x96.json` 及快照清单的 `previous_baseline`，新基线不是旧输入的重建，也不声称完整历史patch已恢复。未声明快照的dirty输入仍按原Git规则检查，不做静默回退。

后续登记维护应使用规范生命周期状态；原验证/部署状态另存事实字段。源码摘要使用证据真实字段名并逐值绑定。固定测试填写实际pytest节点，目录声明展开为明确文件。未绑定Git提交的检查结果放maintenance，不伪造accepted result。新的dirty输入必须保存可核验字节快照，不能只填一个无法重建的摘要。

本轮报告：[registry-repair-20261027.json](manifests/registry-repair-20261027.json)。登记校验不代表重新执行所有历史测试或确认科学有效性；旧迁移报告中的X42限制保留其当时含义。

```bash
python tools/feature_registry.py validate --repo .
python tools/test_runner.py run -- tests/framework/test_feature_registry.py tests/framework/test_registry_baseline_snapshots.py -q
```

## 1. 证据分层

| 层次 | 能证明什么 | 不能据此宣称什么 |
|---|---|---|
| 静态代码/文档核对 | 入口、文件、配置、引用关系存在 | 运行已触发或科学判断正确 |
| fake provider / fixture | 契约、Gate、预算、幂等、故障按输入工作 | 真实模型质量或通用科研效果 |
| 真实组件检查 | 固定解析器、Docker、编译器实际执行 | 任意实验、完整闭环或科学有效性 |
| 真实科研过程 | 某冻结源码/配置/材料/预算下实际发生的检索、调用、提交 | 数量代表充分性，或不完整 Proposal 已通过 |
| 独立 Review / 人工判断 | 对明确材料、版本、协议的正式判断 | 自动免除来源、预算、授权和确定性 Gate |

代码存在、测试通过、流程完成、科学有效分别报告。

## 2. P0–P4b 历史验收快照（不代表当前登记状态）

- 当前 phase4 run `4ee7e52b…` 已归档暂停：8 decisions、0 science、0 Review、0 Proposal、1 problem_anchor、1,304 reads、284 model operations、202 summary operations、3,555,788 spent、477,771 held。
- 当前测试：37 个当前测试文件、162 个 `test_` 函数（旧测试已删除，tag 保留快照）。
- P1a：fake golden slice 与 LERF PDF fake run 已通过；live 03 通过（3 atom + 2 statement / 4 relation / 9 reviews / 7,217 微美元）；reviewer 仅 `rule-source-fidelity/v1`，不是独立科学 Review。
- P1b：live 03 上完成 2 gaps / 10 nearest work / 2 ideas / 2 idea + 4 edge Critic reviews / 1 compare / 1 promote / 1 prune 保留 / 1 最新 Decision Brief，8,162 微美元；P1 合计 15,379 微美元。
- P2 本地五篇 gate：5 papers / 27 evidence / 8 mechanisms / 6 cross-edges / 3 gaps / 3 ideas / 1 method / merge+promote+prune / 4 条 review batch / 4 条 recovery / 受控 stale+rollback，78,491 微美元；P2 collected 102 tests、10 CLI 命令。
- P3：中文 Proposal 1 份、12 claims 全部带 evidence ID、Final Review accepted_with_limits、14 Rubrics 全部评分、11 CLI、P3 16 tests、14,144 微美元。只验收可读性/可追溯性。
- P4a：6 个合成变体 × v1/v2/v3、24 次独立 judge；v2 被拒绝；v3 sandbox 激活；default v1；44,818 微美元。
- P4b：单 topic 8/9；3-topic 2 positive / 1 inconclusive（B1 6胜2负1平、B2 7胜2负、B3 9胜）；人工盲评 deferred；P4b 合计 164,921 微美元。
- `test-catalog-v1.json`：271 个 current path 全部不在当前树中；只作历史。
- `feature-registry-v1.json`：168 features；397 个 fixed test 文件引用中 278 个不存在；混合当前与历史，不能直接当当前验收。
- P0 基线：[p0-baseline-20261020.json](manifests/p0-baseline-20261020.json)。
- 旧运行证据 `p333-*.json` 原样保留，不改写；它们绑定原源码，不证明当前开发树能力。

## 3. 新架构的验收边界（P1 起）

P1a/P1b/P2 的验收按 [TASKS](../docs/TASKS.md) 和 [plan](../docs/plan.md) 执行，重点：

- **来源保真**：accepted claim 必须有 exact quote/span；quote 支持 claim；
- **覆盖**：缺机制/实验/限制/基线记 gap，不判死整批；
- **部分提交**：有效对象先入库；缺陷记 finding；
- **Review 独立**：Reviewer 不看作者摘要/对话；拒绝必须引用 quote；
- **恢复**：not_sent 有界；unknown 保留；崩溃/重启幂等；
- **成本**：按 operation/attempt 记录；不重置、不隐藏；
- **方向树**：promote/prune/merge/rollback 保留历史与费用。

P3 只做**可读性/可追溯性验收**，不宣称科学有效性；人工盲评/baseline 放 P4 可选。

## 4. 测试入口

```powershell
python tools/test_runner.py run -- tests/framework/test_feature_registry.py tests/framework/test_registry_baseline_snapshots.py -q
```

测试使用仓库外隔离目录、fake provider；网络、真实模型、Docker、GPU、解析资源分别显式启用。具体命令以 P1a/P1b handoff 为准；P0 只做文档/链接/JSON 检查。

## 5. 证据与历史

| 记录 | 用途 |
|---|---|
| [p0-baseline-20261020.json](manifests/p0-baseline-20261020.json) | P0 基线：run/账本/计数/文档对账 |
| [p1a-slice-20261020.json](manifests/p1a-slice-20261020.json) | P1a fake + live 证据；机械 Review；非科学接受 |
| [p1b-decision-brief-20261020.json](manifests/p1b-decision-brief-20261020.json) | P1b live gaps/ideas/branches/brief；带限制 |
| [p2-local-five-paper-20261020.json](manifests/p2-local-five-paper-20261020.json) | P2 本地五篇 gate；带限制 |
| [p3-proposal-20261020.json](manifests/p3-proposal-20261020.json) | P3 中文 Proposal + 14 Rubrics；可读性/可追溯性 |
| [p4a-rubric-evolution-20261020.json](manifests/p4a-rubric-evolution-20261020.json) | P4a 自动 rubric 演化；v3 sandbox 激活 |
| [p4b-baseline-20261020.json](manifests/p4b-baseline-20261020.json) | P4b 单 topic baseline；8/9 |
| [p4b-multitopic-20261020.json](manifests/p4b-multitopic-20261020.json) | P4b 3-topic；2 positive / 1 inconclusive |
| [ui-flow-console-20261020.json](manifests/ui-flow-console-20261020.json) | UI-1/UI-2；Proposal HITL + audit |
| [scout-v1-20261020.json](manifests/scout-v1-20261020.json) | Scout v1；arXiv reference-only；0 evidence |
| [scout-admission-20261020.json](manifests/scout-admission-20261020.json) | reference→PDF→P1a；live admitted 4 evidence |
| [full-flow-row-6215-20261020.json](manifests/full-flow-row-6215-20261020.json) | 6-paper 真实闭环；Proposal accepted_with_limits；P4b positive |
| [p2-incremental-20261020.json](manifests/p2-incremental-20261020.json) | P2 supplement；live 7-paper 归档/重建 |
| [p2-impact-20261020.json](manifests/p2-impact-20261020.json) | P2 targeted impact；检测/apply |
| [p3-versioned-20261021.json](manifests/p3-versioned-20261021.json) | P3 版本化重跑；v1–v4 保留；新旧对比 |
| [current-v4-20261021.json](manifests/current-v4-20261021.json) | 当前正式版本 v4；8 papers/9 claims |
| [flow-existing-20261021.json](manifests/flow-existing-20261021.json) | existing P2 → P3/P4b 一条命令；fake |
| [flow-full-20261021.json](manifests/flow-full-20261021.json) | raw row → P2→P3→P4b；auto 路径未全验证 |
| [out-of-scope-20261021.json](manifests/out-of-scope-20261021.json) | 误入硬件论文审计隔离 |
| [query-planner-offline-20261021.json](manifests/query-planner-offline-20261021.json) | query planner 离线样本 |
| [policy-live-v4-20261021.json](manifests/policy-live-v4-20261021.json) | Policy v4 stop；无 dispatch |
| [policy-live-shadow-20261021.json](manifests/policy-live-shadow-20261021.json) | Policy shadow p3→p4b→stop |
| [policy-roles-20261021.json](manifests/policy-roles-20261021.json) | p2 fake shadow / supplement fake unit |
| [policy-roles-live-20261021.json](manifests/policy-roles-live-20261021.json) | p2 live shadow / supplement live dispatch |
| [topic-intake-20261021.json](manifests/topic-intake-20261021.json) | topic → scout → admit live shadow |
| [topic-planner-20261021.json](manifests/topic-planner-20261021.json) | topic brief + coverage judge live |
| [policy-p2-gate-20261021.json](manifests/policy-p2-gate-20261021.json) | 3+ papers but coverage blocked P2 |
| [budget-v2-20261021.json](manifests/budget-v2-20261021.json) | pause → grant → resume live |
| [clean-topic-run-20261021.json](manifests/clean-topic-run-20261021.json) | clean 11-paper P2→P3→P4b |
| [topic-alignment-replay-20261021.json](manifests/topic-alignment-replay-20261021.json) | system leakage proposal blocked by 3-reviewer topic gate |
| [p2-topic-gate-replan-20261021.json](manifests/p2-topic-gate-replan-20261021.json) | P2 replan blocked before promotion |
| [p2-targeted-retarget-20261021.json](manifests/p2-targeted-retarget-20261021.json) | P2 targeted retarget；live 重评 2 ideas |
| [p2-auto-supplement-20261021.json](manifests/p2-auto-supplement-20261021.json) | Policy auto-supplement；fake + live OpenAlex 成功 |
| [legacy-test-audit-20261020.json](manifests/legacy-test-audit-20261020.json) | 旧 ScienceRepository 测试债 bounded audit；5 failed/1 passed |
| [legacy-archive-20261020.json](manifests/legacy-archive-20261020.json) | 旧路径已删除；tag 保留快照 |
| [p4b-benchmark-adapter-20261020.json](manifests/p4b-benchmark-adapter-20261020.json) | AI Idea Bench public row adapter；未跑真实多 row |
| [current-capabilities-v1.json](manifests/current-capabilities-v1.json) | 当前 P1–P4b/bench 能力清单；旧 feature registry 仅历史 |
| [p333-stage6-live-pilot-v1.json](manifests/p333-stage6-live-pilot-v1.json) | 真实 pilot 停点/费用/失败；历史 |
| [p333-materials-validation-v1.json](manifests/p333-materials-validation-v1.json) | M3/M4 维护证据；历史 |
| [feature-registry-v1.json](manifests/feature-registry-v1.json) | 历史功能索引；当前状态需重建 |
| [test-catalog-v1.json](manifests/test-catalog-v1.json) | 历史测试目录；当前路径已失效 |

历史索引见 [docs/history/README.md](../docs/history/README.md)。历史结果只证明其绑定版本；不同源码的通过项不合称最终验收。

## 6. 维护规则

- 每阶段结束更新本文件"当前状态"和证据表。
- 新真实验收写独立 manifest，不改写旧 manifest。
- 不把测试数、fake node 数、artifact 数、内部 accepted 数当科研价值。
- 失败、skip、未运行项单列；不把"未运行"写成"通过"。


X95验收见current-capabilities-v1.json#workbench_lazy_validation：首屏大小、当前权威字段与完整视图一致、完整历史分页/原文、无隐式实验/资源预取、真实库只读以及超大字段逐页/下载原文一致分别验证。速度保留所有样本，不只选择最快值；真实库和固定fixture分别报告。

### X141：单候选开发对照与双解析

完整系统和直接生成使用相同初始公开任务与三篇参考摘要；系统保留授权补检，直接组仅一次生成，因此比较整条流程的质量、交付和成本，不能归因为某个组件。系统统计合格 Plan，直接组统计有效假设，不混用资格。`concise-hypothesis/v1` 建议 80–150 英文单词，长度不是科学 Gate，导出只规范空白。

v2 bundle 显式绑定 arm、预算、开发分母及来源。全部生成冻结后才运行官方提示；直接结果不进入系统运行材料。`official-and-strict/v1` 对同一 raw 保存发布实现的提取结果和严格校验结果：允许无歧义 Markdown 标签，越界、歧义、缺项/重复排序仍不成为有效主分数。解析失败不重评；历史 v1 invalid 保留。单候选 novelty/feasibility 是相对参考假设的二元排序，不能解释为成功概率。

`official-and-strict/v2` 是显式选择的离线重解析版本，补充整行加粗的 `**Rating: 3/10**` 格式；官方提取、数值边界、歧义检查和排序规则不变。原付费请求及默认解析仍为 v1，旧 invalid 不覆盖。对两个实验组的全部原回复统一生成独立解释制品，绑定原结果哈希和解析源码，保留前后差异；不挑选有利回复、不增加评委调用。官方整数提取与严格小数值不同的情况仍须披露。

六题单步校准与旧开发集回归均属于开发材料；固定状态对当前/候选提示各调用一次，不以模型自评作真值。报告逐题缺失、双方有效配对数量、费用、阶段进展、科学修复及争议评审；不将通过率单独当作质量指标。

提示级校准的原始文本与原生结构回执分别报告：离线去除完整且唯一的 Markdown 代码块只能帮助阅读同一回复，不补造引用、rubric 字段或科学判断，不能转成 R1 Review。引用目录或输出契约不完整的校准不能作为原生评审集成通过的证据。校准暴露的归责反例及后续指导版本要分别保存；修订后的行为未复核时明确标记，不把新增提示本身算作修复成功。

开发校准可以否决候选配置。历史提示 v3/v4 在同一归责状态上均未解决上游冲突，因此本次六题保留通过该固定状态检查的 v2；这不是 v2 普遍更优的统计结论。与新版范围、作者和 rubrics 指导组合后须再验证原生完整流程，报告需明确本批实际启用版本，不能将未启用候选的效果归入批次结果。

工程回归还覆盖真实准备入口的完整冻结配置：缺少必需定向检索能力的部分冻结配置须在创建尝试和模型调用前拒绝；完整冻结配置须完成定向检索与 Topic→Plan，并在重放时保留更低的单题预算。封存批次的准备错误与费用进入项目总账，不归作研究假设被科学拒绝，也不与修复后的批次拼成一次运行。

用户后续允许基于运行证据修复并继续开发推进。发生这种接续时，保留固定题目和双方有效配对记录，但按实际源码、指导和 rubrics 分段列示；跨版本的开发流水不能作为统一版本效果估计。无法安全恢复的题保留缺失与全部费用，不以别的题或旧阶段产物补位。新增阶段时限提示尚未做付费行为校准时应明确标记，不把旧版 18 次校准结论转用于新版。

本次补充校准的四个原生 Review 探针只有一个通过原生输出校验，另外三个保留为无效结果；开发运行继续依赖现有独立 Review 和 Gate，不表示所有行为校准通过。v5 的真实评审也仍出现义务正文与结构化时限不一致。候选提示存在、条目数符合 5/8/4/8 和工程回归通过，均不能代替行为校准。

逐题诊断区分 Policy 模型选择、程序安排的作者/评审接续和人工控制。以原生步骤、调用身份和调度回执为依据，不能把每次 Designer 修订都计作一次模型策略决策；暂停期间的监督等待也与模型耗时分别统计。通过原生 Review 的 Plan 仍可能有统计或来源真实性漏检，例如将待执行模拟写成已有计算结果。官方短假设评分不读取完整 Plan，不能验证这些声明；保留原资格和导出，同时单列有证据的漏检，不事后改写参评文本。

The source-repair, relation-review batching and Topic-admission fixtures cover dependency ownership, immutable prepared groups, exact receipt reuse, missing/invalid keyed judgments, unknown retention and user-wait/pause admission release. Nine new relations require three normal Critic calls in the fixed fixture. This verifies call organization, not equal model judgment quality or live latency. Fresh validation uses one pilot before authorizing later bootstrap under the same frozen cohort configuration. Full Plan delivery and scientific qualification remain separate metrics.

X155–X156 validation covers a failed query returning after a frozen screen through native Policy recovery, unchanged original screen/call receipts, visible unscreened material, rejection of original omissions and false empty gaps, plus lower allocations through bootstrap and native multi-Topic scheduling. Read-only projection of the failed pilot is diagnostic evidence only; it neither resumes that execution nor verifies a Plan. Fixed fixtures do not establish scientific improvement.

The X154 shutdown regression covers operator stop followed by observer sealing with a different reason, unchanged sent-operation identity/hold, and original receipt settlement after stop. Single- and two-worker fixtures require draining even when outcome publication or checkpoint projection fails. The existing capacity-recovery tests remain separate: context rejection with a registered bounded output reduction is recoverable, not automatically a reason to stop. An interrupted live response without a captured receipt remains unresolved; offline tests cannot retroactively settle it or qualify its Plan.
