# E-DARA 分阶段计划：Policy 指挥官 + 证据链 + 方向树

## 当前整改：恢复可审计的设计推进

r30 在开题检查点暂停，三个调用结算 $0.024331。启动 Audit 批准后，两个研究问题和六项验证仍被绑定到 Method、Proposal。后继 `minimal-scope-audit/v2` 将未绑定具体候选的验证建议与阶段评审分开，保留用户约束和明确额外目标。离线回放使用 r30 保存的 Planner 和 Audit 响应，Method、Proposal 各从两个必答问题降到一个，六项自动验证清空，原建议仍可审计。回放保留原主问题措辞。主问题是否实际收窄，需用新身份生成并在开题检查点核验。

r23–r29 均未到达 Method。r29 原 Review 的两个阻塞路由分别声明了四个和五个受影响字段。两份纠错都提交了原 schema 允许的子集，但未达到消费者的全覆盖要求。原科学意见和费用保留。离线在 r29 原始内容上采用后继路由规则，原消费校验接受全部 19 项意见及两个路由，未重采样。

设计路由 v3 与阶段资格共用阻塞分类。原评审已明确选定的责任版本及可编辑字段由冻结包解析为精确位置。科学支持仍由 Reviewer 选择。无法解析的路由使用原操作有界纠错，建议和未来义务可随原科学意见交付。

分阶段整改采用 research-design/v2。比较明确差异假设后，独立 Idea Review 合格的未确认候选可推进。Method 和 Plan 分别审核精确设计的贡献差异。最终未确认的完整已评审 Plan 可以受限交付。bounded-design/v2 按同一义务的证据消费累计，仍以独立 Review 判断科研问题是否解决。离线覆盖先否定后修订的合格路径、未确认的受限交付和原生停止；真实效果等待新身份验证。

进一步收敛闭环成本与审核独立性：新增 `research-design/v3`、`stage-rubrics/v9`、`design-repair-routing/v4` 与 `candidate-evidence/v3`，并将 `ideabench_run` 与 `aiib` 入口默认 `rubric_policy` 切换为 `stage-rubrics/v9`（保持 `rubrics.PROTOCOL` 初始化基线 `stage-rubrics/v2` 与显式 `v1..v8` 及冻结历史 run 兼容，`research-design/v3` 与 `design-repair-routing/v4` 保持显式启用）：核心条目锁定 `current`、非核心与特定 `light` Idea partial 来源局限可带条件结转为 `carried_limits`；支持无 `rubric` 的 `upstream_change` 路由并在 recovery 压缩查询体；精简关闭 `atom` 记忆与 offer/hit 阻塞检查；并在单审稿人模式强制跨 `model_family` 选择与校验。当前仅完成离线单元测试，尚未启动付费真实 run。

## Historical: r22 failure repairs and checkpointed validation

r22 remains paused and immutable: $4.387915 settled, zero held/unknown, two Ideas and no Plan. It exposed review-routing consumption, mandatory-action liveness, quota/job identity, scope-fidelity and control-cost gaps; the first prototype did not establish the intended real behavior.

The follow-up implements bounded-design/v1 supervision, routing-v2 recovery through original correction slots, requirement-basis/v1 provenance and audit context, atomic control-cost/v1 ceilings and research-validation/v1 checkpoints. Targeted final offline acceptance and new-run preflight are recorded in evaluation/manifests/r22-followup-20261113.json. Scientific efficacy and the elimination of semantic scope expansion remain unverified until live checkpoints are independently inspected. No new paid launch or r22 resume is authorized by this implementation.

Offline acceptance: 260 selected checks passed, followed by 63 inspection/failure checks and 4 checkpoint/workflow checks after the final refinements (overlapping scopes, not summed). New-run preparation binds the original case/literature boundary/model roles, $7 total, $2.50 closing reserve and $1.50 control ceiling, with minute snapshots and native checkpoint resume commands. Actual launch remains separately authorized. Do not reinterpret a normal scientific stop, technical failure, complete limited delivery or independent scientific pass as one undifferentiated success.


## Historical first prototype: research design oversight (2026-11-13)

P333-X165 implements an explicit native oversight prototype: stage-scoped startup requirements, typed cross-stage repair routing, author needs_policy handoffs, stable problem progress and evidence-bound novelty before Method. Candidate count/revision limits and independent scientific Gate remain. No paid research run or experiment is started; r1–r21 remain immutable.

Research hypothesis: under matched total budgets, epistemic/stage-aware findings routed to feasible actions may reduce unsupported commitments and repeated unproductive revisions while preserving valuable, testable Plan output. This is unverified. Evidence chains, stage review, role separation and bounded repair have direct precedents and are not claimed as novel contributions alone.

Relevant precedents: [RIDAR](https://arxiv.org/html/2610.31372v2) for evidence-bound runtime feedback; [ScientistOne](https://arxiv.org/html/2605.26340v1) for claim-type verification; [From Trajectories to Evidence](https://arxiv.org/html/2608.05235v1) for isolated downstream requirements and bounded handoff repair; [AI co-scientist](https://arxiv.org/html/2502.18864v1) for literature-grounded review and divergent hypothesis evolution. These are system-design references, outside any topic's frozen literature scope unless explicitly admitted there.

Next scientific validation requires independent tasks and judgments, not another success claim from the development topic. External-agent adapters follow demonstrated native benefit. Remaining engineering/recovery limitations must be included in the launch preflight; a prepared configuration is not launch authorization.


## 当前修复路线（2026-11-12）

采用 `candidate-comparison/v2`：保留证据比较，解除三路强制闭环。复用现有 Idea 版本、独立 Review、修订与树；先两个候选，只有前两个分别有据重复才增加第三个，首个 eligible 沿原选择和后续阶段生成独立评审合格 Plan。未知新颖性可以继续科学评审，已有相关工作覆盖的贡献不作为创新推荐；工程故障不代替科学结论。

本阶段实施代码、固定响应测试和真实 output contract 的离线验收，保持 v2 显式 opt-in，r1–r18 只读封存。离线通过后再独立冻结新 run 的源码、配置、输入、模型、预算和停止规则；真实付费启动另行授权。下一步用新身份观察闭环和证据覆盖，分别报告 Plan、Review、新颖性状态、未知账单及成本，再讨论比较策略收益。

## 当前路线（2026-11-05）

X145/X146 修复后的五题新身份复跑已完成，冻结源码 `17f9c30454`；结果 **0/5 合格 Plan，严格五题目标未通过**。5/5 封存，结算 $5.438504、占款零；源码、模型、预算和指导全程冻结。详见 [新批收尾摘要](../evaluation/manifests/aiib-recovery-rerun-closeout-20261105.json)。

用户随后授权 X147→X148→X149：通用恢复与课题隔离、独立完整 Plan 交付与原用户问题续接、Policy v6／rubrics v7 小幅校准。代码与离线验收按三个阶段推进，沿现有作者、版本、预算和共享队列；不放宽严格科学 Gate。完整交付与独立评审通过分别统计，未知占款和封存身份不能通过收尾绕过。此次只包含代码、文档和离线验证；新 run 的冻结配置与真实验收另行讨论，不自动启动下一批。

已观察到显式 motivation 更新并通过后续 Review，以及 Proposal 发现缺陷后回退 Method 的实质修订；正式 Reviewer 等待、同源读取临界区/观察器竞态和合法下载重试仍无真实触发证明。77/78 项最终核对通过，失败为公开种子清单与 PDF 身份错配，不能用哈希一致替代文献身份核验。

上一批冻结源码 `0354cee8ad` 的 0/5、$2.340282 历史保留。两批响应和来源可用性不同，不能将阶段推进或费用差异作为组件因果收益、SOTA、RSI 或泛化证据。外评、其他 agent、消融和实验仍不在当前执行范围。

## 历史路线（2026-11-04，当前授权已由上节取代）

离线收尾与系统讲解材料已完成；下一批共用配置已经选择，但尚未选题、拨款或运行。用户当前只授权整理与配置准备，正式 benchmark 选择继续暂缓。

1. **研究表述。** 以现有代码和历史第 1／2 题讲清 Topic→Plan、候选驱动补证、阶段 Review、版本依赖和部分成果交付；区别已实现机制、真实流程证据与未验证的收益。内容见 [ARCHITECTURE](ARCHITECTURE.md)。
2. **共同配置。** 固定 `f1708c44fa` 运行源码、Policy v5、scope v2、rubrics v6、新 Plan 字段指导和原 DeepSeek/GLM 高思考角色。该选择面向下一批开发使用验收，不是模型效果的整体采用判定；不继续追求零差错而无限增加校准规则。
3. **后续使用验收。** 拟一题旧开发回归加两题新开发题，串行、每题最多 $7；准确输入清单和来源边界尚未冻结。仅在用户另行启动后执行，保留正常科学拒绝、部分成果和人工干预记录；必要机制变更另建版本批次。
4. **正式比较。** 再确定主 benchmark、可比评委与基线、独立数据及组件对照。自动学习准则、RSI 与真实实验仍不在当前执行范围。

共同配置与待绑定项见 [冻结清单](../evaluation/manifests/development-common-config-20261104-v1.json)。第二轮多源码开发得到的 2／6 Plan 不能作为这个统一配置的成功率；旧校准和错误仍保留。以下旧日期路线及额度不是当前启动指令。

历史路线（2026-10-31）：执行用户确认的 X130 主链收敛方案。先统一约束和结构恢复，再验收任务隔离、原结果消费及 Idea 前的有界 CoreSet 修订；复用 Policy、R2、CoreDraft／CoreReview 和既有 preview/apply，不增加另一套调度或费用账。传输最多 4 次尝试，纠错与故障重规划共用 2 次额外模型回合，CoreSet 最多 2 次修订提案；Topic 原 20 美元预算与历史费用保留。离线全链和真实库只读预检通过后，按既有授权复用成果接续原 run 并恢复五分钟监测。普通论文不可获取由系统换来源或放弃，实验启动仍不在本轮授权内。
历史路线基线（2026-10-27）：按原子证据闭环（X92）→单Topic优先DFS（X93）→跨Topic持久批次（X94）推进，各自验收后组合到第一条preparation_ready。不同Topic并行，同Topic只推进一条路径，科学受阻才回退；旧paused/revision8案例保留且不入批次。仅代码、固定HTTP和临时SQLite，不调用真实科研或执行实验。

准备职责基线（X77）：开发者交付资源/工具/权限/恢复的通用能力，实验角色根据实际资源选择材料、框架、环境和实现；缺资源先让用户选择补充或修订。公开来源按额度自主、计算支持用户SSH主机及其既有运行时/GPU驱动、补充并继续只作用关联任务。准备完成交付绑定与完整报价，随后等待实验授权。旧X76人工草案只是开发样例，不自动成为当前研究执行规格。离线验收及界面证据见R5交接§18。

历史准备边界（X76）：Bridge首次登记及回执恢复已离线验证；执行规格和试运行报价仍为草案。下一步先补compute前置回执、subject资源隔离和条件/多模型/多轮槽位接线，再绑定三种真实subject配置、明确评分与token匹配参数，冻结实际试运行请求和完整报价。后续真实试运行需新的明确授权，不恢复已完成Plan-only run。详见R5交接§17，不能把15槽位fixture当作完整Plan执行验证。

历史结果（2026-10-25）：Plan-only run policy-b8485f72d48b4bd9 / exec-ffe6069dae6c41b690d67c948838ca60 已于2026-10-25 19:07:37（Asia/Shanghai）完成plan_reviewed；Plan v3单个独立Review1/1、R1 eligible，执行前义务仍partial/open，未授权实施或实验。最终Plan/评审原文和验证报告已导出，课题累计$3.933233，Plan阶段$0.257725；owner释放、监测已删除。见R5交接§16及plan_only_final。
历史过程：X73因作者执行绑定校验阻塞，X74零费用恢复并进行科学修订，随后用户暂停做X75性能优化，再获授权续接并完成。原失败、暂停、版本和费用均保留；当前终态以上方为准。


> 历史Topic→Proposal真实验证已完成并导出：Idea v2→Method v4→Proposal v1，Proposal三份有效评审、R1 eligible，正式proposal_reviewed；40/40查询处置通过程序验证，无实验。第8组阅读表述已追加事实勘误：该来源提取3节、6条准入证据，未进入本次作者材料且未显式引用；原理由保留，未采用原因不明。新观察区分阅读/准入/作者材料/引用，后续Plan-only现已完成；实施/实验尚未授权。完整导出与核对见现有handoff及current-capabilities-v1.json#live_topic_to_proposal_final。

> 历史路线：R1 → R2 → R3 → R4 → R5，R4 已完成离线工程验收（`P333-X47`，未提交）；R3 已完成离线工程验证，Registry 为未提交的 `in_progress`。R1（`P333-X44`）与 R2（`P333-X45`）已有绑定源码的离线验证，R2 冻结结果为 436 passed；R3 当前源码另有 550 passed / 155.10s 的离线记录。上述离线验收阶段当时未提交或启用真实研究 workspace，不能代替上方当前真实阶段记录。P0–P4b 是此前迁移阶段，旧通过数、Proposal v4 和文本比较结果只对应原冻结源码。上下文见 [CONTEXT](CONTEXT.md)，清单见 [TASKS](TASKS.md)。
>
> 历史路线图、旧交接和旧验收仍保存在 Git 与 [历史索引](history/README.md)，不再作为当前执行依据。

## 0. R1–R5 历史实现路线与边界

| 阶段 | 范围 | 当前边界 |
|---|---|---|
| R1 | 不可变候选/Method/Proposal 版本；精确依赖；统一阶段审核资格与唯一 promotion；CLI/API 消费同一服务 | 代码实施及离线验证；不启用真实课题 |
| R2 | root job/operation/attempt 归属、课题累计预算、控制生效、精确恢复、选择回退 | `P333-X45`；436 项离线回归通过；不启用真实课题，未知外部账单仍保留预留 |
| R3 | 具体科研动作、科学快照、mandate/family、补证与修订、比较选择、进展核对及用户待办 | `P333-X46`，`in_progress`；代码与最小 API/UI 已完成离线工程验证；复用 R1 Gate 与 R2 费用，不自动 merge，不宣称科学有效 |
| R4 | 个人本机浅色工作台，版本/契约编辑、证据与审核、运行与费用、profile 版本 | `P333-X47`；框架 582 项、浏览器 13 项分别通过；R1/R2/R3 仍为权威服务 |
| R5 | ExperimentPlan、资源接口、执行、结果审计与回流 | 先受控验证；真实 pilot 另需明确授权；不先把文本 Proposal 当可执行计划 |

R1 的旧 v1 策略三评及逐项仲裁保留；light-v1 使用 Idea/Method 单评、Proposal 三评且不自动仲裁。中间一般建议不阻断，核心门槛由统一阶段策略决定。审核绑定内容、TopicContract/scope、父版本、证据、规则、配置与实际 calls。`eligible` 只表示可进入指定下一阶段，不是科学证明，也不授权执行实验。

更新科学内容必须创建新版本；运行状态与科学 hash 分离。Promotion 只通过统一服务的事务命令，重查 expected refs、selection revision 和 qualifying bundle；历史 accepted 缺少新绑定时保留为 `legacy_unbound`。复用归档 proposal_facts 的版本/head/依赖逻辑、TaskPackage 冻结输入原则及当前 ArtifactRead/RevisionRecord，不恢复旧仓库或另一套账本。具体契约见 [ARCHITECTURE](ARCHITECTURE.md) §1.1，接口见 [OPERATIONS](OPERATIONS.md) §4。

旧 249 passed 绑定 R1 前 `5cc4b7a`。本轮检查由实际测试输出和 Registry 绑定记录说明；未完成的验收不提前勾选。下面 P0–P4b 计划/预算是历史阶段记录，与本节冲突的固定修订上限、自动 merge、UI 冻结和旧资格策略由 R1–R5 取代。

### 0.1 R3 当前实施边界

依赖顺序是 R1 资格与不可变内容 → R2 执行/预算/恢复 → R3 科研决策。R3 保留 `observe → decide → validate → audit → fresh-check → dispatch → outcome`，将整个 P2/P3 阶段菜单拆为检查、检索、准入、证据评估、单版本作者、独立评审、显式候选选择、结论和用户待办。专家完成委派即返回 Policy，不把作者、评审、选择串成一个隐藏科学流程。

mandate 保存目标阶段、允许动作、候选分配及显式科学额度；默认最多 3 个活跃 Idea artifact，fork 占新位，同 artifact 修订不加位。family 共享累计历史，候选、整族和路线放弃分别生效，路线放弃不释放候选位；重新激活须有审计、原因和容量。默认停滞阈值为同一问题/策略连续 5 轮独立核对无进展，作者修订及其审计/Review 合计一轮。技术未决不计科学失败，也不因换 run、改名或切分问题重置记录。

本轮离线验证覆盖资源预检先于科学准入、上传字节快照进入 P1a、metadata 拒绝来源正文读取绑定实际审计，以及作者格式错误的单次持久子任务。这些路径不授予科学资格、不重抽 unknown，也不替换独立 Review；格式修复继续占用原 action 的 R2 预算。

不设 Policy 步数或执行窗口上限，也不要求达到一个完成数才能继续。步骤编号持续递增用于审计；原回执、失败和费用保留。每轮及每次发送继续核验执行权、预算、控制和依赖；科研结论、资源/预算不足及技术阻塞如实结束或等待。无真实授权时不自动续跑，取消计数不绕过 unknown 或独立科学审核。

恢复验收已验证：科学提交与结果记录之间崩溃时，按原 action/child 与实际命令回执补记同一步；撤销选择须经真实审计，在禁止发送和预算预留的维护范围内完成。不能用新 ID、重新生成或改状态代替这些回执。R3 已完成离线工程验证，最终范围、失败修复及源码绑定见 `evaluation/manifests/current-capabilities-v1.json#r3_validation`；全量 Registry 历史格式问题仍未解决。

用户待办和回答是持久事实。预算申请不等于预算授权；回答不自动发模型请求，额度追加仍走 R2。当前 UI 只增加科研快照、方向累计进展、决定/审计详情、待办回答和结论，完整交互设计属于 R4。

设计验收检查具体候选和问题是否得到正确观察、动作是否遵守精确绑定、拒绝/修订/换分支/等待是否如实记录。实验结论验收属于 R5：`design_ready` 只交接已合格 Proposal 链到 ExperimentPlan 设计，结论仍明确 `empirically_validated=false`。R3 不提前实现或启动 Executor。

新 Policy 默认 `research/offers-v2`，模型一次返回 Offer 选择和 typed 科研任务；程序解析引用、绑定精确事务字段并验证。旧 `research/v1` 和 stage-policy 只用于历史及明确 fake 回归，不是新协议 fallback。X49 延续已有 R1/R2/R3 服务、来源准入和归档 TaskPackage/`research_progress` 的材料与去重机制，不恢复旧 Repository 或另建费用账本。

## 1. 目标与边界

目标是一个**可恢复、可回溯的 autoresearch agent**：

- Policy 根据当前科研状态选择下一步；
- 专家 subagents 执行搜索、原子拆解、证据链、gap、idea、Method/Plan、Proposal；
- 证据链是全局、累积、可查询的；
- 方向树是局部、竞争、可回退的；
- 所有科学 claim 绑定 exact quote/span；Review 独立；
- 预算、unknown、费用和审查历史不被改写。

首个可用交付是 **Evidence Map + Decision Brief**，不是“一次生成完整 Proposal”。Proposal 是后续阶段。

归档 phase4 run `4ee7e52b4ead42db8059459cb82c0a3c` 已暂停保全；不再 resume、不再开维护包。旧 run、旧响应、旧费用、旧 unknown 和旧 manifest 保持只读。

## 2. 锁定取舍

| 项 | 决定 |
|---|---|
| 科研链 | 搜索 → 原子拆解 → 证据链 → gap → 2–3 idea → 独立评审 → Method/Plan → Proposal |
| 首个交付 | Evidence Map + Decision Brief；Proposal 在 P3 |
| Runtime | 不再以 LangGraph 为核心；P1 新薄 job runner；LangChain 暂留 subagent 内 |
| Policy | 科研指挥官；具体 action + 精确 target/version + 预期信息；动作后重新观察 |
| 子 agent | Scout / Atomizer / **独立 Linker** / **GapFinder 与 Ideator 分开** / Critic / Designer / **Editor + Final Reviewer** |
| 证据结构 | claim 级属性图 + Condition 节点；canonical Mechanism；图是派生视图 |
| 压缩 | **抽取式 Evidence Card**；exact quote + conditions + limitations；不做 source 抽象摘要 |
| Review | 来源 admission 与阶段资格分开；R1 必需项全部满足，`insufficient` 不授予资格 |
| 多方向 | **证据全局 + 方向 family**；显式比较选择，修订/fork 继承历史，R1/R2 提供选择回退 |
| 新颖性 | 最近工作证据与科学选择是 R3 的研究决策内容；R1 不用查询数量代替新颖性证明 |
| 科研价值验收 | 按用户选择：P3 只做可读性/可追溯性验收；不宣称科学有效性；人工盲评/baseline 放 P4 可选 |
| 文档 | P0 先清理旧文档，并维护 `plan` / `CONTEXT` / `TASKS` 三份主文档 |
| 交接 | 正式阶段快照 + 验收门槛；上一阶段未验收，不进入下一阶段 |

## 2.1 历史计划对账（2026-10-20）

原始正式阶段是 **P0 → P1 → P2 → P3 → P4（可选）**，没有正式 P5。当前实际执行如下：

| 原计划 | 实际 | 性质 |
|---|---|---|
| P3：Proposal + UX，CLI `init/ask/ingest/run/status/show/review/ledger/export`，`status --tree`，统一 export Map/Brief/Proposal | P3 Proposal 完成；CLI 实际为 `run/status/export/show/review/tree/ledger/claims/sources/rubrics/rubric-learn`；UI 在 P4 之后补齐 | **P3 命令面调整**：`init/ask/ingest` 未实现；`status --tree` 由独立 `tree` 取代；Map/Brief 仍各阶段导出，未做统一 export |
| P4：人工盲评/baseline、JEV、memory、外部评委、真实实验、报告编译 | 做了 P4a rubric evolution、P4b 自动 baseline、AI Idea Bench 3 topic、UI-1/2 HITL | **范围扩展**：P4a/bench/UI 不是原计划；人工盲评、JEV/memory、外部评委、真实实验、报告编译仍未做 |
| P4 可选，不自动进主线 | 连续做了 3-topic 验证和 UI | **优先级偏离**：验证偏多，UX 后补 |
| 没有正式 P5 | 口头用过 P5 占位 | **术语纠正**：P5 不是当前正式阶段 |

结论：

- 核心主线没有走错；
- P3 UX 补晚了；
- P4 被扩展成 rubric/benchmark/UI，但原计划的人工验证没有做；
- 从现在起，扩展能力必须明确标注为 extension，不能反过来冒充原始 Gate；
- 人工盲评是唯一能把 v3 从 sandbox 提升为 default 的外部标准，继续 **deferred**；
- P4c 需要真实环境/预算，当前不启动。

### 当时的停止条件（已由 §0 更新）

- 不再新增 topic（除非用户重新授权）；
- 当时 UI 冻结在可用版；现在已规划 R4 工作台重做；
- default rubric 保持 v1，v3 只在 sandbox；
- P4c/P5 不启动；
- 新增功能必须先说明是原计划还是 extension；
- 旧 `ScienceRepository` 已从当前树删除，`edara-framework` 入口已移除；tag `archive/pre-legacy-retirement-20261020` 保留快照。

## 3. 目标架构

### 3.1 科研链

```text
Frame → Scout（检索/获取/解析 + PaperOutline）
      → Atomizer（按 section 读；atom/statement + exact quote）
      → Linker（supports/contradicts/bounds/extends；边带条件/quote）
      → GapFinder（conflict / unexplored_condition / missing_bridge…）
      → NearestWork（每个 gap/idea 的最近邻检索）
      → Ideator（2–3 个方向：operator + 预测 + 反例）
      → Critic（独立评审）
      → Designer（Method / ValidationPlan）
      → Editor（装配 Proposal）
      → Final Reviewer（终审）
```

Policy 在链外选择下一步，可回退/循环：

`ingest / atomize / link / find_gap / nearest_work / ideate / critique / design / write / spawn / advance / compare / promote / prune / merge / rollback / repair / stop`。

### 3.2 证据链

- 节点：`Paper / Span / Atom / Statement / Mechanism / Condition / Gap / Idea / Review`。
- 边：`supports / contradicts / bounds / extends / requires / enables / alternative_to / tested_by / derived_from / combines`。
- 每条边带 conditions、source_span_ids、status、review_ids。
- `Condition` 是一等节点（task/dataset/scale/supervision/metric）。
- `Mechanism` 跨论文 canonical；论文内 atom 是实例。
- 图是 atom/statement/relation/review 的派生索引，带 artifact 外键，可重建；权威仍是 artifact。
- Gap motifs：`conflict / unexplored_condition / missing_bridge / isolated_mechanism / baseline_gap / measurement_gap / boundary_gap / transfer_gap / assumption_gap`。

### 3.3 压缩与 Review

三层：

1. **Evidence Store（无损）**：PDF、section、span、exact quote、hash。
2. **Evidence Card（抽取式）**：claim + exact quotes + conditions + limitations + source；没有 quote 不能 admitted。
3. **Working Context（有损）**：3–8 张 card + 1-hop graph + current failure + schema；只压缩状态/工具回执，不压缩 source。

来源 Review 的历史分类（R1 阶段资格另按 §0）：

| code | 性质 | 处理 |
|---|---|---|
| `quote_missing` / `quote_not_support` / `source_unauthorized` | blocking | 该 claim rejected |
| `condition_unknown` / `limitation_missing` | non-blocking | accepted_with_limits |
| `coverage_gap` / `baseline_missing` | non-blocking | gap/finding |
| `insufficient_context` | 非科学负评 | 补 quote/read_section；不重开 task |
| `insufficient_repeat` | 停止 | 保留 open issue，不再循环 |

旧“每 claim 一次修订 + 一次复审”不再是通用上限。R1 保存新版本与审核绑定，`insufficient` 不授予资格；Reviewer 只看系统构造的 allowed-scope packet。R3 按问题、证据和独立进展决定具体修订，R2 负责原操作恢复；重复提交不能增加科学资格。

### 3.4 方向树

- 证据全局累积；Search/Atomize/Link 不是竞争分支，失败 scout 不删除论文。
- Gap/Idea/Method 用 branch；`Branch` 有 parent、status、budget、statepoint。
- 状态：`open/active/succeeded/failed/pruned/merged/stale/blocked`。
- 操作：spawn / advance / compare / promote / prune / merge / rollback / stop。
- 回退：通过 R1/R2 追加撤销或重新选择；恢复历史内容产生新版本，制品、费用、unknown 和原审核保留。
- R3 默认候选目标 2、最多 3 个活跃 Idea artifact，包含同 family fork，由 mandate 明示；不沿用固定 depth 2–3 的修订截断。比较依据逐项保存，选择只消费 R1 eligible 资格。
- family、问题和策略窗口承接跨版本工作；R1 不自动合并，不以未审合并结果替换已审候选。

### 3.5 Runtime

- `jobs`：queued/running/done/failed/blocked；lease + input hash；崩溃后 lease 过期 + 幂等提交。
- `calls`：request/response/cost/phase；not_sent/unknown/settled；与 artifact 提交同事务。
- `decisions`：observation hash、action space、intent/target、branch_id、rationale、cost。
- `statepoints`：分支执行位置。
- 单进程、单 writer、SQLite WAL；P1 并发 2，P2 并发 4。
- 部分提交：有效 atom/statement 先入库；缺 relation/mapping/coverage 记 finding；不回滚整单。

## 4. 历史迁移阶段（P0–P4b）

以下验收和费用属于各自 handoff 的冻结运行；不能用于认证本轮 R1 或其他 topic。当前任务顺序以 §0 为准。

### P0：文档对账与基线冻结

**目标**：先消除旧文档误导，建立三份主文档和可核对基线；不做代码重构。

**交付**：

- 当前 run 归档；只读核对 decisions/science/reviews/proposal/reads/operations/费用；
- 记录 branch/HEAD、source version、工作树、用户修改；
- 文档对账：重写 `plan` / `ARCHITECTURE` / `OPERATIONS` / `README` / `evaluation/README`；标历史 `HANDOFF-2026-10-20`、`test-catalog`、`feature-registry`；
- 生成 `CONTEXT`、`TASKS`、`history/README`；
- `docs/handoffs/phase0.md`；
- `evaluation/manifests/p0-baseline-20261020.json`。

**验收**：当前 run 零写入；spent/held/unknown/source 与 pilot 一致；三份主文档存在且链接有效；旧证据未删；P0 交接完整。

**交接/停止**：P0 已验收（用户以“继续”授权进入 P1a）。

### P1a：单篇 Evidence Map（≤$0.4）

**目标**：`Scout（本地 ingest/PaperOutline）→ Atomizer → Linker → Evidence Map + Review`，不做外部检索和分支树；近邻检索从 P1b 开始。

**交付**：薄 runner；最小 `research.db`；Scout/Atomizer/Linker；Evidence Card；claim 硬 Gate/覆盖软 Gate；partial admission；关闭 summary/memory；删除 sync 测试栈。

**验收**：1 篇（近邻检索为 P1b 起的要求，P1a 不做外部搜索）；2–3 atom、3–5 edge、1 份 Evidence Map、1 次 source-fidelity Review；≤$0.4；0 外部维护；0 有效对象丢失；0 summary；崩溃/重启幂等；not_sent 有界；unknown 保留。

**当前状态（2026-10-20）**：薄 runner、最小 `research.db`、Scout/Atomizer/Linker、Evidence Card、partial admission、CLI 已实现；P1a 定向 32 项测试通过；LERF PDF fake run 与 live run 均通过。live 03：20 sections / 3 selected / 3 atom + 2 statement / 4 edge / 9 source-fidelity reviews / 7,217 微美元（≤400,000）；无 unknown/not_sent，0 summary，0 外部维护。P1a 工程 gate 达到，但科学有效性未证；待用户验收后进入 P1b。

**交接/停止**：`docs/handoffs/phase1a.md`；不验收停在本阶段，不进入 P1b。

### P1b：Decision Brief + 两个 idea 分支（≤$0.6）

**目标**：`GapFinder → NearestWork → Ideator（2 分支）→ Critic → compare/promote/prune → Decision Brief`。

**交付**：GapFinder/Ideator/Critic/BriefWriter；NearestWork（Scout 模式）；branches/statepoints；2 个 idea 分支；1 次 compare、1 promote、1 prune；Decision Brief。

**验收**：1–2 gap、2 个 idea、1 份 NearestWork 表、1 次 compare、1 promote、1 prune、1 份 Decision Brief；P1 合计 ≤$1；0 有效对象丢失；0 summary；崩溃/重启幂等。

**当前状态（2026-10-20）**：P1b live 已完成：2 gaps、10 条 NearestWork（6 gap + 4 idea 继承）、2 个 idea 分支（measurement/combine）、2 次 idea Critic + 4 次 edge Critic（GLM-5.3-flash）、1 compare、1 promote、1 prune 保留、1 份最新 Decision Brief（3 个历史版本保留）；P1b 花费 8,162 微美元，P1 合计 15,379 微美元（≤$1）。限制：第二个 gap 未生成分支；idea 级 NearestWork 继承 gap 检索、未单独查询；NearestWork 未做语义审核；Critic 不是同行评审；无实验。

**交接/停止**：`docs/handoffs/phase1b.md`；用户验收 P1b 前不启动 P2。

### P2：多篇证据图 + 方向树 + Method/Plan（≤$5）

**目标**：3–5 篇；跨论文证据图；2–3 gap；2–3 idea；每支 1–2 method；best-first；Brief 或 Proposal。

**交付**：完整 Policy/subagents；canonical mechanism/条件对齐；merge/stale/rollback；Review 4–8 条/批；一张 recovery 表；删除旧 lane/guard/attempt/continuation；CLI 9 命令；冻结 study/report/experiment。

**验收**：3–5 篇、2–3 gap、2–3 idea、1–2 method、1 promote/merge、1 prune、1 次 stale/rollback；≤$5；0 unknown 重发；0 未入账；0 外部维护；0 有效对象丢失；测试 100–150。

**交接/停止**：`docs/handoffs/phase2.md`；P2 已验收，P3 已完成最小可用版。

### P3：Proposal + UX

**目标**：Editor 装配 + Final Reviewer + 可读 Proposal + CLI/export。

**交付（2026-10-20 调整）**：选中/merge 分支 → Designer Method/Plan → Editor → Final Reviewer；实际 CLI 为 `edara-p3 run/status/export/show/review/tree/ledger/claims/sources/rubrics/rubric-learn`；UI 为 `edara-ui`（只读 + Proposal HITL）；14 Rubrics 只用于 Proposal Review。原 `init/ask/ingest` 与统一 export Map/Brief 不再作为当前未完成项，理由见 §2.1；`status --tree` 由独立 `tree` 取代。

**验收**：一份可读 Proposal 或明确 incomplete；人能回答缺口/依据/验证/反证；无 fake acceptance；费用/unknown/分支记录完整。P3 只做可读性/可追溯性验收，不宣称科学有效性。

**当前状态（2026-10-20）**：P3 最小可用版完成：中文 Proposal 1 份、12 claims 全部带 evidence ID、Final Reviewer accepted_with_limits（readability 5 / traceability 5 / grounding 4 / falsifiability 5）、14 项 Rubric 全部评分、11 个 CLI 命令、P3 花费 14,144 微美元；P1+P2+P3 合计 108,014 微美元。限制：live 首轮 accepted_with_limits 未触发修订；动态 rubric 只有 1 个 observation；无实验。

**P4b 当前状态（2026-10-20）**：单 topic 8/9；3-topic multi-topic 为 2 positive / 1 inconclusive：B1 6胜2负1平（0.722）、B2 7胜2负（0.778）、B3 9胜（1.0）。row-6215（code）已 materialize 但未跑。P4b 总花费 164,921 微美元；P1+P2+P3+P4a+P4b 合计 478,292 微美元。人工盲评 deferred；P4c/P5 未启动。

**P4a 当前状态（2026-10-20）**：自动代理实验完成：6 个合成变体、24 次独立 judge；v2（15 criteria）因 overclaim 退步被拒绝；v3（17 criteria）相对 v1/v2 无回归并改进 no_evidence/no_unknowns/overclaim，仅在 sandbox 激活；default 保持 v1；P4a 花费 44,818 微美元；P1+P2+P3+P4a 合计 152,832 微美元；人工盲评 deferred。

**AI Idea Bench row adapter（2026-10-20）**：新增 `edara-bench`，只接受 development public case；校验 3–5 篇 references、拒绝 private answer 字段、materialize 出独立 row workspace；真实多 row 仍需官方数据包/PDF。

**UI-1/UI-2/UI-3（2026-10-20）**：`edara-ui` 7 个页面（含 Comparison/Rubrics）；SQLite 读用 `mode=ro`；动作走 append-only `ui_human_actions`；Proposal HITL + Rubric candidate reject/request/approve-sandbox；default rubric 仍不通过 UI 修改；6 UI tests。pause/run control 仍未做。

**交接/停止**：`docs/handoffs/phase3.md`、`docs/handoffs/phase4a.md`、`docs/handoffs/ui1.md`；P4b/P4c/P5 可选能力另行授权，不自动启动。

### P4：可选能力

原计划包括人工盲评/baseline、JEV、memory、外部评委、真实实验、报告编译、Study/Reporting。每项单独开关、预算、验收；不自动进入主线。

**已做的扩展（不是原 P4 Gate）**：

- P4a rubric evolution（v2 拒绝，v3 sandbox）；
- P4b 自动 baseline（单 topic 8/9；3-topic 2 positive / 1 inconclusive）；
- AI Idea Bench public row adapter；
- UI-1 只读流程台 + UI-2 Proposal HITL。

**仍未做**：人工盲评、JEV/memory、外部评委、真实实验、报告编译。P4c 的启动条件：人工盲评/多 topic 结论 + 明确 benchmark/GPU/预算，缺一不启动。

## 5. 阶段交接规则

每阶段结束写 `docs/handoffs/phaseN.md`，至少包含：

1. 身份：branch、HEAD、source version、工作树、用户修改；
2. 范围：目标、未做事项；
3. 改动：新增/修改/删除文件；schema/CLI 变化；
4. 验证：测试命令/结果、真实/fake run、费用/unknown、崩溃恢复、分支操作；
5. 验收清单：逐条通过/未通过/未验证；
6. 未决问题/风险与下一阶段依赖；
7. 回滚：上一阶段 branch/commit 或 statepoint；旧 run 只读；
8. 下一阶段入口。

硬规则：上一阶段未验收，不进入下一阶段；不用新 run 掩盖失败；不 push/merge；不覆盖用户文件和未跟踪改动；每阶段结束由用户验收。

## 6. 删除/冻结

| 对象 | 阶段 | 处理 |
|---|---|---|
| `runtime/graph.py`、`policy.py`、`workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个 sync 测试 | P1a | 删除 |
| 逐案 guard、maintenance-preview/apply、attempt/continuation | P2 | 归档；旧 run 冻结包只读 |
| 5 条反馈 lane | P2 | 合并为一张 recovery 表 |
| `study_*`、`report_*`、`experiments` | P2 | 冻结为 optional |
| summary/memory 默认路径 | P1a | 关闭；代码留待 A/B |
| test-catalog/feature-registry 旧条目 | P0/P2 | 标历史/重建 |
| 10/11 CLI 命令 | P2/P3 | 收敛为 9 |

保留：ledger reserve/settle、unknown 不重发、source/document/chunk/hash、exact quote、独立 Review、版本 hash、owner 锁、statepoint。

## 7. 测试与指标

- P0：文档链接/引用检查；无代码测试。
- P1a：20–30 个核心测试（ledger/unknown、Evidence Card、quote 硬 Gate、partial admission、crash/restart）。
- P1b：15–20 个（NearestWork、branch spawn/compare/promote/prune、statepoint）。
- P2：总计 100–150（multi-paper、graph、merge/stale/rollback、concurrency、recovery）。
- 指标：attributability、coverage、false rejection、unsupported claim rate、成本、重复读取比例。
- 不以测试数、fake node 数、artifact 数、内部 accepted 数代替科研价值。

## 8. 风险与假设

- P1a/P1b 仍偏大：每阶段只做单篇；不验收就停。
- 图抽取错误：Reviewer 审核 atom/edge；小词表；每篇限节点/边；图可重建。
- Review 误拒：claim 硬 Gate + 覆盖软 Gate；`insufficient` 不冒充 rejected；拒绝必须引用 quote。
- 分支爆炸/重复计费：证据全局共享；breadth 2–3、depth 2–3、分支预算；best-first。
- 模型能力：单篇 2–3 atom 仍失败，瓶颈是模型/任务；换更强模型或更窄任务。
- 文档清理耗时：P0 只做对账/重写当前文档，不重写所有历史 manifest。
- 旧证据：旧 run 只读；冻结包保留；不迁移旧 DB。

## 9. 维护规则

- 本文件只写目标、阶段、验收、交接；不写流水账。
- 关键文件、ADR、当前状态写 [CONTEXT](CONTEXT.md)。
- 可勾选任务、证据路径写 [TASKS](TASKS.md)。
- 每阶段开始/结束更新三份文档；每完成一个任务勾选并写证据。
- 历史文档和 manifest 只追加索引，不改写；真实 run、响应、费用、失败保持原样。
