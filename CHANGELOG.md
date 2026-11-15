# 变更记录

## 2026-11-15：Policy 上下文压缩 / KV 前缀对齐与 Comparator 全局语料可见性

- 新增 opt-in `policy-selection-packet/v7` 与 `bounded-decision/v2`（由 `bounded-design/v2` 或 `research-design/v3` 触发）：压缩已推进/已评审 artifact payload、限制非矛盾/非核心 `atom_evidence_needs` 卡片正文、收敛冗余 `atom_history` card offers，并将静态/半静态字段前置排序（`order_selection_packet_for_cache`）以提高连续 step 的 KV prefix cache 命中率；保留 `v1..v6`、`bounded-decision/v1` 与历史回放字节不变。
- `research/candidate_comparison.py` 在 `build_packet` 中新增 `corpus_evidence`（仅纳入当前 round 许可、非 `p2_excluded_papers`、状态为 `admitted` 且已复核为 `accepted`/`accepted_with_limits`、未被候选正文直接引用的主题语料），并在 `system` / `validate_output` / `output_schema` / `validate_correction` 中开放对语料 `evidence_id` 与跨候选相关工作的引用校验，同时保留无 `corpus_evidence` 历史回执 `recompute` 行为不变。

- Add opt-in research-design/v1: stage-scoped requirements, cross-stage repair feedback, missing-input author handoffs, stable issue progress and evidence-bound Method advancement. Historical protocols retained; no paid validation claimed.

## 2026-11-12：显式 candidate-comparison/v2

- 保留候选比较，取消新 v2 中强制三 operator、全候选 Review／修订与统一 portfolio winner 门；先两个候选，仅两个均有据重复时开放第三个，首个独立 eligible 候选沿原树继续到 Plan。
- 新颖性未确认允许继续独立科学评审；有据重复排除创新推荐。比较器输出只排序和解释，不授资格；科学终态、工程失败、unknown 账单和 Plan 资格分别记录。
- 补齐比较器及旧 portfolio reviewer 的真实 output contract；复用 R2 有界新 attempt 修格式，禁止改写已有科学判断及 unknown 重发。旧 run、响应和费用不变。
- 开题明确当前禁止执行不等于未来研究只能文献综述；用户明确 literature-only 范围继续遵守。此次仅代码与离线验收，未启动付费探针。

## 2026-11-12：startup-contract/v2

- 新 run 默认 `startup-contract/v2`：`problem_scope` + `problem_questions` + `validation_requirements` + `optional_extensions` 分离；Idea 只要求 primary problem question，Method/Proposal 才要求全部问题与 `validation:` criteria。
- v2 planner 不再把机制/候选组件/具体消融写进 scope；audit 检查开放问题和通用验证义务；audit `revise` 或确定性可修正错误最多触发一次 planner 自动修订，第二次失败才 `startup_revision_required`。
- v1 `TopicBrief`、旧 manifest、旧 run 和 r1–r17 数据库保持冻结；`scope-calibration/v2` 历史字节不变。

## 2026-11-12：Idea 阶段审判校准与单候选 Portfolio 修复

- 新增 `stage-rubrics/v8`：Idea `att-01` 只判断机制、前提和假设是否清楚相容，不要求 parameter/FLOP-matched 对照或最终实验参数；Idea `dat-01` 将不影响 claim 的来源遗漏视为 limitation/advisory。v8 接入与 v7 相同的 Reviewer/Arbiter 系统指导、ReviewPacket 上游投影和 author packet 指导。
- `PortfolioReviewTask.candidate_refs` 允许单候选；多候选 offer 仍由 `offers.py` 精确设置 `minItems = len(candidate_ids)`，单候选仅用于 single-eligible fallback。
- 默认 `repair_limit_per_lineage` 从 1 改为 2；显式 1 的旧配置仍合法。
- 新增 `scope-calibration/v3`（planner scope 目标 <=1200 字符）；`v2` 的历史字节保持不变。`bench/aiib.py` 默认 v3，CLI 增加 `--scope-guidance-version`。
- f948 的全局 “所有 maxLength 字符串留 10%” correction 提示已回退，避免影响 topic/reason/ID 等字段；scope 采用 1500 上限与 v3 的 1200 目标。

## 2026-11-11：Portfolio Review 运行时与隔离恢复修复

- `review_portfolio` 允许绑定全部已评审 Idea 候选（含独立评审为 ineligible 的方向），runtime 不再要求每个 parent 都 eligible；仅确定性 frontier 可选。
- Review route 只继承 topic/目标 family 的 problem；其他 family 的 problem 不再触发 `problem_unbound`，作者/证据动作仍要求精确 family ancestry。
- 已保存草稿的 Review 因 `atom_search_required` 失败并被 task-isolated 时，若其余阻塞仅为检索门或仅剩 isolation，author-review router 让位给 Policy 的搜索/修订路径，不再直接 `technical_blocked`；修订产生的新版本拥有新的 Review 任务身份。
- 上述修复与 ReviewBundle 冻结绑定共同支撑 r7～r12 诊断链；r12 已创建全部 3 个方向，因单次 search batch 报价超过剩余预算而暂停。

## 2026-11-11：ReviewBundle 冻结绑定与检索边界稳定性

- `ResearchService`：已完成 Review 的 `review_packet` / `review_binding` 直接复用内在不可变字段匹配的 Bundle 所冻结的 `search_obligations`、`candidate_evidence`、`required_criteria` 与 `reference_catalog`；同一版本多 Bundle 时优先最新已完成 Bundle，其次最新可恢复 Bundle。后续 `seek_evidence`/`admit_evidence`/`assess_evidence` 不再追溯作废已完成 Review。
- `eligibility`：已完成 Bundle 的资格不再因轮次后续检索状态变化而回退；新增非阻塞 `post_review_evidence_available` advisory 暴露评审后新证据。新证据仍通过新版本/修订或 `qualified-research-reopen/v1` 进入科学结论；版本内容、rubric、契约或上游资格变化仍按原规则失效。
- `author_basis_projection`：`atoms.unbound` 非空（无 atom 关联的孤立 statement）不再标为 ready，从源头阻止草案误选 `technical_basis_unbound` 证据。
- `repair_history`：未送审的 `source_revision` 只统计自最近一次已完成 Review 以来的未审周期，评审后的科学修复仍按整条 lineage 累计。
- r6 真实数据库只读回放：`rv-abc03c7d005...` 与 `rv-898b5e05f230...` 均稳定命中各自已完成 Bundle，数据库零修改；孤立 statement `ev-b6e81a1afc169d5d37e02625` 不再进入 ready 列表。

## 2026-11-11：Gate 0.5 多方向纪律与检索边界自动降级

- `research_tree`：新根 Idea 接管焦点时同步把树状态置为 `active`；对当前已激活分支重复 `activate_path` 直接返回 `research_tree_path_active`；探索期只能在仍需评审或仍有科学修复配额的根方向之间切换，已 `eligible` 或修复耗尽的方向不再被切回。
- `action_contract`：已 `eligible` 的候选方向在 Portfolio 选出 Winner 前禁止 `revise`/`reopen`；存在未审或待修复方向时禁止创建新方向（`idea_portfolio_active_direction_pending`）；`request_user_input` 在存在 `source_revision` 或其他可执行科学工作时关闭，避免检索限额耗尽后停机问用户。
- 检索边界：`source_revision` 不再占用科学修复配额，未送审的 source-boundary 修订单独计数；配额/外部源耗尽且无可执行检索时，atom 标记为 `searched_bounded` 并交独立 Review 以已声明 limitation 裁决；source-bounded 修订只能引用已检索证据。
- `research_scope`：candidate-first round 可冻结 `research_scope` 而无需 fresh 重算；portfolio 未显式指定时默认 `max_initial_queries=18`，并由 `ideabench_run` 透传到 round 与执行配置。
- 新建根 Idea 可将既有候选方向的研究问题作为动机引用，而不再被误判为 `problem_unbound`；证据动作和修订仍要求精确 family ancestry。

## 2026-11-10：Gate 0 多方向路由与本地恢复修复（X158/X70）

- `research_tree`：portfolio 探索期新建的根 Idea 自动接管 Review 焦点，先前合格的根方向保持 `active`；允许在根 Idea 分支间切换。`select_candidate` 选出 winner 后自动把 `active_branch_id` 切回 winner 分支并追加 `select_portfolio_winner` 事件，winner 不再被“最后探索分支”锁死。
- `science`：`configure_research_tree` 与 `plan_authorization_preview` 不再抹除已冻结的 `idea_portfolio` 配置和 `review_portfolio` 权限，仅在没有 portfolio 时移除。
- `idea_portfolio`：三方向 Review 完成且修复额度耗尽后，单 eligible 方向可按单候选 portfolio（空 `pairings`）优雅降级晋级；零 eligible 或精确候选集 review 失败时标记 `portfolio_exhausted` 并收敛无意义的证据扩张动作。
- JSON 本地恢复：冻结结构证明支持 `if`／`then`／`else`／`contains`／`unevaluatedProperties` 的结构投影与最多两个相邻闭合符；`preview_json_recovery` 在纯语法不足时直接尝试 contract closure。r3 Step 10 的原始围栏文本已只读恢复为合法 assessments，未购买新模型调用、未改写原响应。
- 单测覆盖 `priority-dfs/v1` + `author-review/v1` + `idea-portfolio/v1` 全链路、单合格降级、零合格收敛，以及真实围栏/双闭合符样本。

## 2026-11-10：证据评估短引用与传输边界（X159）

- `policy_evidence_assessment` 新调用改用 `p1/e1` 短引用，程序按当前 packet 精确映射回完整问题与证据 ID，避免长哈希截断被当成近似引用。
- 额外解释字段继续拒绝；source observation、inference 和 missing evidence仍写入 `reason`/`limitations`，历史完整 ID fixture 可无损规范化。
- live 探针发现通用 `131072` 输出上限导致证据修复等待至 `ReadTimeout`；本次保留原 `outcome_unknown`，后续使用独立有界 profile，不盲重发旧请求。
- 有界 profile 的真实复测又发现 portfolio 在仅有单一 Idea lineage 时提前开放 Method；Offer 与最终 binding 已同时要求当前 receipt winner，探针在 Method 前停止，未继续付费路线。

## 2026-11-10：可信约束 Idea Portfolio（X158）

- 新增显式 `idea-portfolio/v1`：三个独立 Idea 方向、每 lineage 一次修复、一次独立 `review_portfolio` 和确定性 `idea-portfolio-receipt/v1`。
- `select_candidate` 在 portfolio 模式只接受 receipt winner；新颖性不足显式标记 `novelty_limited`，不会伪造 Review 通过或自动重发 reviewer 失败。
- 选中 winner 被下游 Review 精确路由到 Idea 时，允许一次自动回溯：修订并重审 Idea，旧 receipt 失效，再生成带失效依据的 superseding receipt；不能直接改选 sibling，第二次失效进入用户决策。
- r3 真实探针证明首条 eligible Idea 会被单路 progress guard 错当成“禁止新候选”；portfolio 模式现允许继续建立不同 lineage/operator，其他容量、Review 和 receipt Gate 不变。
- 新增 `idea-portfolio-report` 只读复算 `Trusted Yield@3`；旧单路 Policy、KDD/Proposal/Plan 报告和费用/unknown 行为保持兼容。
- 定向测试覆盖方向、repair、hard fail、stale、reviewer 失败、winner 选择和 fake 端到端 Plan。

## 2026-11-09：三臂 Idea 对照与成熟度敏感性（X157）

- 新增 `ai-scientist-v2` Idea arm 和显式 external import；旧 EvoScientist 默认及两臂 v1 报告保持兼容。
- 新增 `ideabench-idea-report-v2`，分开生成三组外部配对；E-DARA mixed-source 结果只在 exact source cohort 内汇总。
- `ideabench-idea-report-v2` 支持按已完成外部臂生成正式子集报告；三份外部输入必须成组提供，`arms_included` 与 `pairings` 明确范围，后续臂完成后可追加完整三臂报告。
- 新增 `ideabench-export-maturity`，从现有数据库只读导出 Proposal 和 Plan 敏感性；不重跑 E-DARA，不替代终态 Idea 主比较。
- 三臂、source-cohort 隔离、Proposal/Plan 投影及旧两臂行为纳入定向测试。

## 2026-11-06：批次终态读取复用（X75）

- 批次单题投影复用现有 `read_scope`，减少重复资格与完整性计算；每次读取结束即丢弃，保留 R2 当次控制和预算检查。
- 真实保存状态只读对照的输出哈希一致；不改历史成果、模型、指导或费用。

## 2026-11-06：收尾评审等待与授权续接一致性（X148）

- 收尾的动作目录和最终校验共用精确未完成 Review 匹配：回执绑定 job 或 bundle＋version，不以相同版本、等待时间或任意技术失败作为豁免。原生阶段 handoff 的命令回执链可保留原交付答复；任意 mandate 修订、题目契约变化或缺少回执均不能继承该授权。
- 不改变科学资格、模型、指导、原响应及累计预算；离线覆盖精确等待、异源阻塞和阶段切换后的完整交付。

## 2026-11-06：批次识别原生模型恢复权限（X125/X154）

- 调度器核对原操作的恢复权限、关闭证明、剩余次数和预算，允许已授权恢复及成功后保留旧占款的后续工作；未授权 unknown 继续阻塞。
- 单题和多题测试覆盖原身份续接、旧占款不释放、不刷新预算、不重复发送，以及无证明、耗尽和预算边界。
- 原生 AIIB 监测和收尾抽为共用内部函数，供已授权、已暂停且无在途 worker 的协调器更换使用；原启动仍拒绝重复，不重新开题。

## 2026-11-06：批次停止幂等与回执排空修复（X154）

- 已请求停止的执行不再用原幂等键提交不同原因或控制版本，避免人工停止与观察器封存冲突。
- 先停止所有受影响题目的新派发；封存或观察失败时仍等待原 worker 结束，保留错误及在途回执。
- 离线覆盖单题、双题、观察失败、停止后正常结算，以及 unknown 不释放或重发。模型、rubrics 和指导未改。

## 2026-11-06：后到来源投影与剩余额度接线（X155–X156）

- 冻结筛选后返回的新来源显式列为未筛选，不再使旧筛选失效；原始遗漏、回执错配与虚假空缺口继续拒绝。
- 按查询完成时间区分后到材料，兼容原查询恢复和新重试身份；保留已完成筛选和费用。
- 原生 AIIB 使用现有预算字段传播不超过单题上限的较小额度，供新尝试扣除已花费用后继续；不增加账本或预算。
- 保持模型、rubrics、指导与严格资格检查，封存 run 只读。

## 2026-11-05：原生轮次目标与首步前错误（X151）

- 显式 Plan 目标进入原轮次预览和创建回执；共享 benchmark 初始化与 fresh-derived 开题保留目标，既有轮次不能改写。
- Policy 初始化前绑定原执行身份；失败消息和错误码进入执行结果及 Batch 投影。
- 尚无 Policy 行时按确切执行/轮次导出开题部分成果和原错误，不产生新的科研记录或科学资格。
- 补原生开题到首个 Policy 动作的单题/多题固定响应测试；不改指导、模型和旧 run。

## 2026-11-05：完整 Plan 四题真实试跑收尾

- 新四题完成开题，首个 Policy 步骤前共同暴露轮次目标硬编码与执行冻结目标冲突，完整/合格 Plan 均 0/4，全部封存。
- 只读定位与单题离线复现确认根因；记录预检衔接覆盖缺口和早期错误投影问题，不把失败归因于科研质量或多题串扰。
- 结算 $0.033760、本批占款零；未改代码、指导、模型或预算，未恢复封存 run、未付费诊断。本次不实施修复。

## 2026-11-05：题目累计预算取代收尾预留（X150）

- 删除 X148 的未来作者及纠错费用预留、发送拦截和预算触发收尾；各阶段共享原题目累计上限。
- 保留 R2 逐请求报价、原子占款、失败结算、unknown 和原纠错次数；收尾作者同样受硬上限约束。
- 不改变模型参数、Policy v6、rubrics v7、scope v2 或作者指导。预算不足保留部分成果，不自动获得额外额度。

## 2026-11-05：职责校准与恢复集成（X149）

- 新增显式 Policy v6、rubrics v7 和对应作者指导，保持旧版本、scope v2、原科学接受标准及模型配置。
- Proposal／Plan 输入增加精确、范围内的上游定义与字面差异导航；不以作者自述或文本差异代替独立判断。
- 集成验证补齐 waiting 筛选复用、partial 查询保留和原生显式技术恢复衔接；发送与分支退出竞争保留单一操作及未知占款。
- 批次识别合法来源等待并按原回执到期续接，不误封存、不重置下载次数、不恢复已封存身份。

## 2026-11-05：完整 Plan 交付与可续接等待（X148）

- 新增显式 `plan_delivered`，沿原作者/版本/预算机制补齐当前方案，并分别披露完整性、评审状态与科学资格。

## 2026-11-10：Plan 修复路由与外部限制交付

- 新 Plan Review 增加 `plan-repair-routing/v1`，把局部设计、补证、外部限制、最近上游冲突和用户范围冲突分开记录；路由不改变科学 verdict。
- 普通 Plan 失败默认只修 Plan；只有带精确 `responsible_version`、影响字段和上下游冲突引用的 upstream finding 才能自动重开最近祖先。
- 所有 blocking finding 仅为外部限制、搜索完成、依赖闭包完整且作者再次确认 Plan 不变后，才沿现有 `plan_delivered` 机制交付未通过 Plan；科学资格、执行授权和历史评审保持分离。
- 发送前保护剩余作者报价；单次否决不收尾，仍有独立修复则继续修复，费用和 unknown 不清除。
- 用户问题保留原执行并释放 worker 名额；有效回答幂等续接，封存身份不能复活。
- 共享账户故障使用模型回执定位并暂停受影响成员；来源技术失败后可修订原依赖，不要求先获得替代证据才允许修改。

## 2026-11-05：任务退出与跨课题恢复（X147）

- 失败分支的原生作废回执同时约束后续发送与共享队列释放，保留未知结果及费用。
- prepared/waiting/completed 筛选绑定原输入，后续命中单独保留。
- 原始来源草稿支持已有有界纠错；补充字段路径、错误值和允许引用诊断。
- AIIB 准备与 live 启动前增加只读 PDF 身份核验；不替换或修改旧材料。

## 2026-11-05：公开来源重试衔接（X146）

- 确认 3 项下载恢复失败来自同一系统缺陷：原生 retry_ready 被任务隔离投影否决，未发生第二次下载。
- 复用已结束分支和原生来源回执证明，允许有界重试的当前观察继续调度；历史失败、费用和准入不变。
- 原 3 项测试断言未修改；补充 8 项权限与只读性测试，公开来源测试 15 项通过。保持 rubrics/指导、旧 run 和付费调用边界。
- 相邻回归发现并修正 4 项过时终态断言及 1 项缺少失败身份的测试夹具，相关 19 项通过；相应生产逻辑未改。

## 2026-11-05：通用工程恢复（X145）

- Reviewer 正常等待保留原操作并进入既有恢复，来源 sibling 检查区分零 attempt 与真正未知；复用来源锁隔离不同目标。
- 观察器发现 worker 退出后重读原生状态，防止旧 running 快照覆盖正常 waiting/完成。
- 显式新 motivation 绑定 Policy 所选证据并保存新材料；紧凑观察保留精确检索和材料依赖。
- 仅离线固定响应测试；不改 rubrics/指导、不发起付费调用、不恢复已封存 run。

## 2026-11-05：AI Idea Bench 原生开发批次（X144）

- 记录冻结五题收尾和未修复的实际限制：5/5 封存、0/5 合格 Plan，费用 $2.340282、占款零。准备验收不代表真实全链可靠性；冻结后没有热修复，后续改动待复盘讨论。

- 新增公开五种子输入准备、原生批次运行与完整成果导出；旧 KDD 入口保持语义。
- 复用已有 bootstrap、Policy、R2、共享容量和部分交付，冻结每题累计预算与禁止重跑的尝试身份。
- 新增只读进展快照与失败封存；unknown 原占款保留，工程失败不触发人工修补或重新采样。
- 本次不新增 rubrics、科研 policy、外部评分或实验执行能力。


## 2026-11-04：离线恢复与已有成果交付（X143）

- 新增 `edara-policy deliver`、工作台只读交付入口及 Policy 返回后的交付文件，研究未完成时仍保留草稿、精确依赖、证据、评审、问题和累计费用。
- 交付失败另报错误，不覆盖原运行状态；快照按内容哈希原子发布，未审核内容不升级为合格 Plan。
- 新 Plan 包澄清单位/条件、独立单位一致性、seed 和假设字段；旧请求继续使用其保存的说明和响应契约，无新增 Gate 条目。
- 保留 Policy/rubrics 候选状态，更新流程、恢复和验证文档；本轮仅离线验证，没有新增付费运行。

## 2026-11-04：第二轮开发收尾与候选科学指导（X142）

- 新增显式 `goal-context/v5`，从实际使用的 v2 派生，指导检查修订归责、局部能力与已有授权、来源真实性和额外范围承诺；动作与响应 schema 不变。
- 新增显式 `stage-rubrics/v6` 与对应作者指导，保持 5／8／4／8 项职责，强调计算真实性、统计一致性、来源条件与 Proposal 的上游忠实整合。尚未真实行为校准，不自动切换旧运行。
- 可选种子标题按原文件 sha256 绑定，仅改善未读材料的辨识，不产生证据准入；IdeaBench `public-supplement/v2` 接入这一通用能力。
- v6 ReviewPacket 只补入继承义务实际指向的精确依赖祖先，仍按当前 scope 投影；不载入任意版本或修改旧义务时限。
- 更新 README、当前决定、后续计划与验收索引，区分第二轮 2／6 原生合格 Plan、开发期工程修复和科学漏检。真实 run 保持只读，本次未发起付费调用。

## 2026-11-02：恢复与准备流程整合

- 将结构投影接入原字段恢复，保留旧请求与失败；仅在证明旧恢复丢失确定性投影时增加有界槽位，普通上限和责任引用补全各按原协议核验。
- 作者缺材料的交接和人类答复进入 Policy；同一材料不能靠换写任务重复购买作者调用。已授权的上游重开使受影响的下游版本重新评审。
- 已审核 Plan 通过显式准备授权与追加交接回执继续；旧完成记录、检索回执和费用保留。可选 NsJail CPU 后端复用 R2 效果记录，准备权限不授予真实实验。

## 2026-11-02：阶段职责与测量有效性（X131）

- 新 `stage-rubrics/v2` 使用 15 项标准库和阶段子集：Idea 5、Method 8、Proposal 4、Plan 8、Result 7、Synthesis 6；Author、评审包、schema 和 Gate 共用同一规范。
- Method 明确检查研究对象与测量有效性；当前职责不可延期或用其他高分抵消。合并重复评分，保留用户范围、必需 RQ、来源核验及独立 Review。
- 显式迁移保留旧评审、原始输出、失败及费用，要求新绑定重评；未决调用不重发。未来义务保留责任和期限，Preparation 继续以工程回执判定。

## 2026-11-02：任务绑定的读取复用与租约保护（X75 maintenance）

- 子任务绑定和发送前依赖校验复用已有快照内的科学证明，减少写事务中重复验证；保留历史范围、完整审核及实时依赖检查。
- 模型和实验任务在耗时校验后再次核对租约及控制，再预留费用或登记启动；不延长租约，不释放历史 unknown。
- 补充依赖变化、证明复用、校验期间租约到期的模型／实验负例，历史副本已验证局部绑定及作者请求一致性，完整原步骤续跑验收待完成。

## 2026-11-01：独立审核的纠错范围与恢复（X131 maintenance）

- 每个冻结 Reviewer 使用自己的两个原输出纠错槽位，容量恢复计入同一上限；已完成的兄弟审核继续复用，重启或换步骤不能增加次数。
- 审核进度不再重置任务故障身份。技术恢复只允许原目标自身的审核进度变化，仍核对原 ReviewPacket、其他资格状态、材料、授权和费用，保留历史失败与科学判断。

## 2026-10-31：候选审核查询无损去重（X131 maintenance）

- 新候选材料只发送一份完整的逐平台检索结果，移除可证明完全相同的顶层副本；保留成功、失败、原文、反证和全部限制。
- 精确匹配的已冻结 v1 包保持原格式与审核回放，新材料绑定 v2 与其引用目录。历史响应、科学结论、费用和查询额度不改写。
- 覆盖无损还原、未匹配结果保留、旧审核回放与新格式到独立 Plan Gate 的贯通；真实库副本验证去重后可还原全部科学材料。

## 2026-10-31：原始模型调用的有界容量恢复（X131 maintenance）

- 完整、无答案的上下文拒绝复用已有纠错槽位，保留完整原输入，只降低子调用输出上限；与字段纠错和重规划共用两次额外回合。
- 原 raw、失败、未知费用和独立判断保持；消费回执指向实际成功响应，原 Review 步骤沿现有完成回执发布。
- 来源、检索义务、Core 材料及任务隔离共用 R2 未决调用判定，消除已恢复但因保留费用再次阻塞的重复规则。
- 增加暂停／重启、预算、混合字段纠错、独立审核发布及候选到 Plan Gate 故障贯通测试；历史副本回放仅证明工程链路，不代表真实科学合格。

## 2026-10-31：并发任务领取与部分成果恢复（X131 maintenance）

- 路径版本校验读取现有 cursor，移除写锁内重复构建研究树；子任务创建和绑定原子完成。
- 并行故障保留结构化诊断，来源恢复复用成功成员；补证引起的资格投影失效不改写原独立判断，也不授予科学晋升。
- 批次复用单项的 need 停止规则，历史不再允许开启新查询的成员由原消费者隔离并重新规划，保留历史与费用。

## 2026-10-31：审核字段纠错的容量恢复与发布贯通（X131 maintenance）

- 完整的字段纠错容量拒绝消费原槽位；仅在剩余原槽位降低子调用输出上限，不重发拒绝请求、不裁剪材料、不改原 Reviewer 配置。
- 派发和响应重放使用同一配置授权检查；保留拒绝 raw、失败、未知费用占用及原判断，暂停、取消和预算检查继续生效。
- R1 首次审核、恢复和资格检查统一读取已验证的消费回执，补齐纠错完成后正式发布的链路。负面判断仍进入科研修订。
- 程序路由恢复分开核验原请求与系统附加的科研轮次，统一 Review、修订、准备三个入口；候选到 Plan 测试在路由冻结后主动暂停再恢复。
- 未消费完成的 Review 继续原步骤和准入，不复用 `pending/unavailable` 为成功缓存；用既有完成回执保留原技术失败 outcome，并发布原独立判断。覆盖重启、原准入复用、材料变化、次数耗尽及发布幂等性。

## 2026-10-31：候选驱动主链与共同恢复（X131）

- 新请求使用 `idea-first-evidence/v3`：先生成有正文依据的候选，再补证并独立审核；保留完整依赖、相关反证、必要研究问题和阶段 Gate。
- 条件 `search_scope` 和批次诊断归入共享契约；取消首轮四查询下限，保留累计次数及阶段额度。
- 共同任务失败出口支持类别诊断、隔离子任务和合法独立工作；同轮策略转换沿现有 preview/apply，保留原配置、已付结果及全部费用，并保持暂停。
- 增加候选到 Plan 的固定响应贯通、科学负例、旧契约重放和来源响应本地消费验证。真实 run 未启动，实验未执行。

## 2026-10-31：语法恢复衔接字段纠错

- 单个损坏字段头可按原 schema 的明确字段归属本地恢复；所有原值和损坏头附注保留，其他字段缺陷继续进入现有有界纠错。
- 历史语法失败的只读预检能够发现后续字段修复路径；执行仍先记录语法证明，再由原消费者发布，保留科学判断和费用。
- 合并解析器回执标识映射，避免预览、写入和重放校验分别维护规则；覆盖组合缺陷及纠错到独立 Plan Gate 的流程。

## 2026-10-31：有效来源否决直接进入修订

- 来源 Review 复用 Core Review 的否决规则：有效独立否决无需填满仅为接受所需的全部覆盖，引用与判词一致性仍校验。
- 已付否决由原恢复回执和消费者发布，保留历史失败与费用；旧引用解释回执仍可验证，新有效否决不再要求解释或重审。
- 补充接受／否决负例、历史回执及否决到修订、独立审核和 Plan Gate 的完整流程。

## 2026-10-31：核心修订必须处理受阻项

- 新恢复材料冻结必须降级或移出的核心，避免仅增加其他核心而耗尽两次修订机会；沿现有验证、拒绝回执和独立审核执行。
- 覆盖缺口必须公开，旧冻结提案及审核保留；不把技术失败改成科学否定，不返还历史额度。
- 研究树候选切换接入已有任务隔离回执，已静止且费用清楚的局部失败不再阻断独立路径；未知结果、在途任务和完整性问题仍阻断。

## 2026-10-31：审核与批次恢复边界

- 分组检索引用共用解析入口，独立审核取得完整原查询结果；初始 Topic 查询统一剩余额度，恢复原任务不重复计数。
- 唯一完整 JSON 代码块可恢复，外围说明保留为附注；科学判断、原始响应和失败费用不改写。
- 审核准备故障纳入原任务隔离；原技术恢复回执支持批次失败成员，成功成员和旧部分完成记录保留，续跑追加回执。
- 来源续跑只对实际依赖核验，其他核心完成评估不再阻断原材料任务。增加审核故障、批次暂停／恢复到独立 Plan Gate 的组合验证。
- 已下载解析、尚未发布的来源以原 HTTP 回执和内容哈希恢复提取，不再次下载；原 audit／任务的纠错消费只计一次。

## 2026-10-31：保留同一问题的多项覆盖缺口

- 来源选择、Core 选择和冻结审核材料允许多项缺口属于同一研究问题，保留每条原始说明。
- 删除与输出 schema 不一致的重复问题限制；范围校验、显式缺口和独立科学审核继续执行。
- 增加多缺口到独立 Plan Gate 的全流程、来源审核接受／否决和非法问题引用检查。

## 2026-10-31：核心修订保留兼容评估

- 独立审核后的核心清单仅改写入选理由时，可通过原复用回执沿用未变目标的评估；限制条件和材料变化仍阻止复用。
- 增加接受／否决、恢复读取及材料变更负例，保留原审核和研究额度。

## 2026-10-31：空引用集合的确定性恢复

- 冻结 schema 明确不允许任何成员、且空集合有效时，将无效成员保留为非执行元数据，使用唯一合法的空集合，不购买额外模型判断。
- 组合结构错误复用现有字段纠错；清单修正集合本身，不再要求从空枚举选择一个值。旧请求、纠错槽位和失败费用仍按原回执校验。
- 读取失败不会成为科学证据；独立消费者仍检查支持、缺口、未完成工作和引用条件。

## 2026-10-31：公开 PDF 重定向与原来源恢复

- 地址身份规范化不再撤销服务端给出的 PDF 重定向，修复 arXiv 后缀反复添加导致的循环。
- 从原 HTTP 回执证明旧客户端改写循环后，复用来源级三次尝试上限；保留旧失败、费用和已付筛选，真实拒绝访问不因修复被反复重试。
- 增加下载器到独立 Plan Gate、原付费来源恢复、已跳过来源再次读取及新失败停止的验证；更新过时的用户补论文测试预期。

## 2026-10-31：主链约束、通用有界恢复与核心修订

- 菜单、冻结输出 schema、编译器和原子查询预留共享额度；按目标实际剩余量派发，冻结范围可省略并由系统绑定，组合结构错误一次反馈。
- 主链模型角色通过原 R2 纠错槽位完成字段修复。额外字段保存在回执元数据中，独立审核仅看冻结材料和缺项；有效判断及部分补项在暂停、重启后保留。
- 任务故障按类别隔离和重规划；同一任务材料的纠错与故障重规划共用两次额外回合。已隔离批次成员与成功成员均可重放，预算、未知费用和外部副作用边界不变。
- Core gap 核验全部系统绑定查询与候选处置；事实引用仍严格核验。Idea 前最多两次 CoreSet 修订提案，通过独立 Review 才激活，兼容评估通过显式回执复用。
- 扩展原 preview/apply 处理已付选择的迟到校验和工程修复后的原消费者恢复；历史 config、原始输出、失败和费用不重写。
- R2 升级补充父任务索引，避免恢复与状态构建反复扫描大段历史 payload；材料窗口的补充引用按稳定顺序保留，进程重启不扰动目录。
- 普通问题证据评估与作者动作共享必需 Core Gate 前置条件；冻结约束升级触发未执行选择重新观察，已有付费消费者仍按原材料恢复。
- 历史首轮不足首次评估最低查询数时，允许在原剩余轮次和额度内补足；补证、初次评估的相互等待不再形成死锁。
## 2026-10-30：已付 Core Exploration 消费与来源限制

- 未完成评估的覆盖缺引用保留为诊断，原 needs_more 判词可发布；正面结论仍受引用和独立证据约束。
- 允许引用审核包内该目标的原论文；已核验来源跳过可作为 gap 的访问限制，失败不变成科学事实或用户补论文任务。
- 按原包继续消费多个已付输出，解除已发布输出的旧技术等待，重新观察未付费空任务槽；保留全部原响应、失败和费用。
- 增加历史失败恢复到计划 Gate、来源处置反例、无新调用复用和终态重放测试。
- 执行目录摘要不再重复加载每个执行的完整诊断；保留原轮次范围、顺序和详情入口。

## 2026-10-30：冻结任务字段与自动纠错衔接

- 冻结 search_scope、批次目标/需求与搜索上限错误现在提供字段诊断，接入原 Offer 内最多两次任务纠错。
- 结论误填机器身份时明确要求移除，程序仍绑定原版本和范围；不开放预算、授权或科学结论重采样。
- 增加历史已付响应恢复、原任务派发到独立计划 Gate、费用与原审核保留、终态零新增调用测试。

## 2026-10-30：单篇补证下载失败不再终止整个研究

- Core Review 后的单成员与并行补证自动记录不可读来源并继续其他候选，不要求用户补论文；原失败、已完成来源、审核和费用保留。
- 修复 DOI 重定向到 arXiv 摘要页后未继续使用 PDF URL 的遗漏；每一跳仍执行公开网络校验。
- 原批次按所有成员的冻结输入续跑，复用已付费筛选和完成成员；历史 failed run 复用既有预检/恢复回执，完整保存旧失败。
- 科学 Gate 核验具体来源处置后解除旧下载阻挡；新增单篇/全部失败、三路并行、历史失败恢复、独立审核至计划 Gate 的完整链路测试。

## 2026-10-30：补审回执与正式发布链路修复

- 修复 v7 将原始输出摘要误与去除回显后的结果摘要比较，导致首轮成功补审无法发布的问题；沿用原冻结请求，不放宽原始响应、材料和科学 Gate 校验。
- 补审进度和第二轮缺项计算使用既有字段投影，保留带合法身份回显的有效判断，避免重复补审；历史失败解除检查与正式发布使用相同 Gate 规范化，避免默认字段差异造成再次阻塞。
- 补测单轮成功、两轮部分补齐、旧 v6 绑定、篡改拒绝、发布中断后的零发送接续，以及模型暂时失败到正式计划评审的完整链路。

## 2026-10-30：模型服务有界重试与 Core Review 自动补审

- 纯模型临时 HTTP、连接故障和可核验已关闭传输的网络异常共用四次尝试上限，持久退避、随机抖动、Retry-After 与合作式控制；共享容量释放不等于释放未知费用。
- 原始响应按 attempt 保留，首个完整成功响应只消费一次；旧库无损迁移，旧响应、失败和累计费用不重写。
- 正常 Policy 自动复用最多两轮漏项补审，第二轮只处理剩余项；接受要求完整覆盖，独立否决进入修订，保留旧判断与原科学 Gate。
- 新增 CLI/Workbench 的历史恢复预检与追加授权入口；保存授权后仍暂停，resume 不重置额度。本次验收不发真实模型请求或恢复真实 run。

## 2026-10-30：不可访问来源自主恢复与 parser 排队

- CoreSet 冻结前，系统可基于原访问失败回执放弃或替换不可访问核心来源，复用来源作者和独立 Review；每轮最多 3 个恢复提案，保留原清单、失败与费用，不要求用户提供论文。
- 候选池或恢复额度耗尽时，`needs_resources` 返回明确的必要来源与停止原因，Workbench 显示恢复进度；不绕过 Core Review 或扩大 Topic 预算。
- 研究树通过已接受修订与原 HTTP 回执核对来源失败的适用性，允许已退出清单的来源失败保留为历史记录；其他未决操作和 unknown 继续阻断。
- 单槽 parser 改为跨进程有界排队，等待与解析分别计时，支持暂停/停止取消；避免槽位争用造成来源 worker 失败及额外 Policy 重选。
- 本次验证限于离线固定 provider 与本地进程；真实研究保持原等待/暂停状态。

## 2026-10-30：聚焦检索、并行证据链与科研记忆分层

- 新轮次可选冻结 `edara.research-scope/focused-v1`：最多 8 篇核心来源、10–20 个 core atom、每核 4–8 个新查询和 4 次完整读取；Core evidence 阶段硬顶 120 查询/60 读取。少于 10 个核心需提交 `core_count_gap`，不能为凑数提升弱原子。
- 每个核心完成首轮搜索后先做独立评估；只有 `needs_more` 才允许下一轮。Core Exploration v2 必须逐项说明四类关系覆盖，不按关系类型强制四套检索。
- 已审核来源按最多 3 篇批处理；Policy 可一次选择最多 3 个原子 need 并行执行。worker 使用独立 SQLite connection、执行上下文和既有 R2 child job，保留终端复用、预算与 unknown 边界。
- 新 Policy 投影默认只携带科研内容、当前必要动作码和 detail refs；原始错误、重试、stale 与恢复流水继续保留，但不再反复进入模型上下文。
- model-json 增加窄范围空键数组成员恢复：仅当删除冗余 `"":` 包装后可得到唯一完整 JSON 时生效，原 raw、失败与费用不变。
- 真实 focused round 验证补齐了批次成本预检、科学 admission round 绑定、核心来源读取授权和 blocked source 过滤；来源批次只处理当前可执行成员，技术等待不会占据后续批次。
- 真实 round 已处理 7/8 个已选核心来源，因两个公开来源无可执行读取路径停在 `needs_resources`；未新增 unknown、未放宽科学 Gate，也未把访问失败写成科学 gap。
- 旧轮、历史响应、费用和 Review 不改写；真实 round 的资源边界单独保留，不据此声称科学完成。

## 2026-10-29：项目检查点与 Git 整理

- 纳入现有执行、研究、逐核心补证、独立审核、工作台实现及配套测试、文档和登记快照。
- 更新入口导航和本次提交/push授权，排除研究导出、SQLite状态和凭据；按原字节保留源码和验证材料。
- 保留当前端点缺陷、研究暂停和未完成科学验收；本次不运行科研或实验。

## X54当前维护：atomize字段无损解释（preview ready）

- 既有投影仅在atomize与精确冻结schema下，将缺省plural对应的非空singular limitation全文解释为单元素limitations列表；歧义、错类型/错schema拒绝，原raw/失败/费用与科学Gate保持。
- 首次23项通过，真实只读3 atoms/1 statement与限制保持；尚待apply。新证据另建current维护索引，不改X54历史验收，不新增Feature。

## P333-X113：CoreSet独立Review缺项追加（组合已正式冻结CoreSet）

- 专属core-review-completion/v1和output-correction/v6复用R2单child/报价/账本，原Reviewer profile及完整packet保持；旧判断文本不发送，原5 findings锁定，任一新增负评使组合needs_revision，原完整Gate不改。
- 模块13+2、旧C2 47与新执行7通过/2断言失败后2项补验分别保存。补充token计数仍unverified，不用原usage或wire字节替代；报价上界与实费分开。
- 真实21 checks由单次child完成，新增46824 microUSD，组合accepted，原响应/失败/费用保持；同exec9b3已恢复running/revision4。原5+补21组合Review已由正常pipeline正式accepted冻结13核心/3 coverage gaps，逐核心探索刚开始；原单份不完整Review保留，全核心探索与Plan尚未完成。

## P333-X112：来源Review强身份引用解释（已由正常pipeline消费）

- 以原同round输入SHA/ingestion/parser及arXiv页眉证明唯一selected工作，仅显式解释findings候选引用并追加原R2处理回执；不改判词、理由、顺序、原包/响应/失败/费用。
- 复用现有CLI、consumed/unpublished/正式record入口，accepted与needs_revision保持原资格；弱身份、歧义、未选/外来目标与科学字段篡改拒绝。selected版本未知，不授予PDF字节/版本等价或正文/原子缓存复用。
- 原消费/CLI17项、集成2项及最终模块/集成14项分次通过，早期收集/fixture错误保留。真实CLI已apply，原历史/单次attempt/预算不变、新模型调用0；来源Review随后由正常pipeline正式发布accepted，原Review仍1 attempt/0.033738美元；CoreSet与Plan尚未完成；普通权限读取缓存5项及28篇/原packet一致验证另记。

## P333-X111：最多12篇核心来源与同轮复用（未发布，保存输出待恢复）

- 相关候选和本轮核心来源分开，模型按相关性、技术覆盖及重复选择最多12篇并独立审核；少于12不凑满，种子不保送且计入上限，同篇已知别名不能重复占位。输入保留完整候选及原判断，输出只需选中核心/必要显式辅助，Review逐核心覆盖四维；未列候选系统标记unselected，不制造新评级。
- 同轮已完成解析/抽取/核验复用原身份，未选来源保留辅助/候补/后续补证，其待处理状态不阻塞核心形成、原子不自动成为核心。12限制论文，原子去重/CoreSet独立审核及全核心探索Gate保持。
- 显式来源策略通过既有R2事务接续当前round，旧paused父执行合法stop、原配置/响应/retained占用/Topic预算保留；不重开研究轮次或资金账本。
- 启动前修正v1接续沿用旧Policy run身份的问题：v2为新执行派生独立run；已创建但未启动的queued执行仅在无工作/租约/额外未知的精确边界通过原子stop/submit替换，旧v1回执、配置和步骤原样保留。28项定向补验通过，未把旧通过记录改写为一次无失败回归。
- Policy消费者reason改为遵守原wire schema的min1无max，去除隐藏max2000，保留完整已付理由和原失败/费用；短/长reason零发送回放补验2项通过，首轮2项fixture失败与12项原检查通过分别保留。
- 来源身份的结构对象用既有canonical digest判重，原packet不改；SourceChoice/CoreSet保留部分覆盖与同RQ剩余gap，scope并集与独立Review不放宽。85项相关检查和后续8项窄验通过；原已付12来源草稿可零发送复用，尚未审核/冻结，原失败与费用保留。
- 正式草稿发布先对调用方结果和原消费正文使用同一合法validator，再精确比较，避免合法默认值差异误报；不放过科学字段改动。临时SQLite发布/幂等9项通过，精确拒绝码5项补验通过，真实原响应未重买且仍待独立Review。
- 精确核验后复用完整partial中的合法admitted子项，原partial/rejected保持；必要读取同时识别candidate/paper身份，只由当前必要来源wait影响停止。13项定向通过，只读来源投影12/12完成，CoreDraft可用而CoreSet/Idea Gate尚未通过。
- 工作台分开显示相关候选、核心paper与Core原子，来源独立审核前不显示完成比例，理由与审核按需读取。
- 精简输出后16个新契约及相关合计85项通过，过渡15项、原API相关84项与R1补验1项分别通过，工作台此前9个有效节点通过，未列候选投影补充后4项窄验通过；较早75/85项及测试API、浏览器环境/选择器失败与补验分别保留。初次Registry valid226及新单题组合1项通过保留；后者以1篇来源/3核心原子到离线首Plan。实际原子替换已产生独立run的queued执行，旧行与费用保持；真实科学完成另验，未实验、提交或push。

## P333-X110：公共PDF来源级技术等待（未发布，真实续跑待验）

- 公共HTTP回执与来源级等待复用jobs/events；有其他可执行已选来源时继续，等待项完整保留，全部必要读取不可执行才整体等待。
- 原问题保持未答复，不伪称资源到位；挑战/权限/无hint不自动重试，明确到期重试按原round/规范URL终态回执累计最多3次。直接Admission/CLI/原子补证共用获取门禁，URL/DNS/redirect/time/size/PDF保护保持。
- 下载31项、pipeline5项通过；相关40项通过与1旧断言失败后的补验分别保留。旧202/header仅离线分类，真实继续读取尚待执行。

## P333-X109：来源前置窗口、阶段义务与冻结历史选择（未发布，真实续跑待验）

- 复用原材料分页优先当前轮已选未处理来源与sections，不缩小完整选择集；前置阶段不提前激活原子闭包。
- 菜单和直接入口共用先来源/Core任务的阶段门禁，仍允许初始检索、明确零结果、独立修订及真实源缺口查询。
- 历史已执行选择按原R2冻结包/所选Offer/observation/selection/query/round证明，不用今日整菜单抹掉旧查询；当前派发门禁保持。
- 分别保存窗口3项+原6项、阶段34项后窄修16项、历史7项+原35项通过及此前fixture失败。已捕获原Policy选择仅在所选项仍一致enabled、完整结算及发布控制允许时零发送消费，23项先验及11项补验保留。
- fresh单题组合1项通过（168.36秒），全核心先于作者、旧历史不变、零重放新调用/实现/实验；真实题仍单独验收。

## P333-X108：有界冗余JSON闭合符恢复（未发布，本地恢复已执行）

- 新规则json-redundant-closures/v1及processor model-json-redundant-closures/v1，在资源界限内证明最少删除的唯一结构；仅移除字符串外冗余closer，其他原字节和科学值不动。
- 复用本地解析与R2 processing，旧v1回执由原算法验证；歧义、未知/截断、重复键替代或不完整证明拒绝，不购买模型、不授予科学通过。
- 73项定向检查与原assessment临时副本零发送恢复通过；CLI原round绑定另19项通过，主执行已零发送恢复原assessment，原失败execution和费用保留。

## P333-X107：未发布筛选补漏与Core等待路由（未发布，真实恢复中）

- Core消费只解释明确声明且精确匹配的系统元数据，使用原R2核验输出；保留原raw、合同、失败与费用。
- 新冻结missing-items/v1使用output-correction/v5，保留完整原候选上下文，仅要求模型返回缺项；系统原序合并已有结果并保存/重算投影摘要。沿用原C2单次槽位与Topic预算，不重采样旧判断，不代替独立Core Review。
- Core未消费输出进入现有output_pending并使用本轮合同判断；复用Policy付费选择前的等待门禁，有合法独立工作时仍可推进，不新增控制器。
- 完整输入超出原最大输出总窗时，新冻结core-completion-output-cap/v1仅降低该C2 child输出上限，R2验证原profile身份和价格不变；旧v4/v5回执保留，相关47项通过。
- 缺项/C2相关51项及等待路由新增4项、相关14项通过；后续读取复用55项、真正Policy/Dispatcher消费组合及相关11项通过，旧手动发布组合和fixture失败保留。真实补漏已成功，当前在技术暂停后的恢复阶段，尚无新plan_reviewed。旧暂停案例不动，不实验、提交或push。

## P333-X103–X106：Topic核心前置与科学轮次（未发布，验收中）

- 新执行默认topic-core-first-atom/v2，先独立审核核心集合并逐核心探索评估，再允许Idea；引用闭包另作约束，四类关系不变，补证单元不自动成为核心。
- 同Topic幂等轮次预览/创建隔离旧科学版本、Review、焦点和树状态，保留原预算、占用、失败。
- X106支持用户明确选择的fresh-derived/v1完整重算：仅原PDF作为输入，重新规划/Audit及所有派生处理；命中、来源身份、解析缓存和输出按round隔离。保留累计搜索责任并明确新增有界工作上限，费用仍同Topic累计。
- Reviewer短别名仅在原冻结目录唯一解释，原判决、请求、raw及费用不改，不重买原评审。
- UI分开展示全核心和引用闭包，成员/评估按需读取；轮次URL、草稿和阅读位置隔离。薄入口分开零发送预览/创建与既有Policy提交。
- 分层及fresh单题/双题离线闭环已保存；一次冻结完整回归为2419通过、7失败、1跳过，定向修复补验分别保留。真实新轮初筛缺项及技术恢复见X107；未恢复旧线或旧暂停案例，未实验、提交或push。

## P333-X102：保留已拒绝请求的计费责任后继续

- 新冻结配置可明确保留一笔完整已捕获上下文拒绝的未确认费用；原请求、失败、占用和Topic总额不变，新工作继续使用剩余额。
- 新执行提交、原请求禁止重发和DFS路线门禁复用同一证据验证；其他unknown不获许可，原独立Review与实验边界不变。
- 研究树通过既有前驱链显示当前执行，保留原配置归属；已完成的来源修复由精确旧回执验证。

## P333-X101：原子历史决策输入

- 新Policy包将原子补搜的完整查询历史改为可追溯摘要，保留目标、累计约束、费用、关系审核和科学限制，详情仍通过原inspect读取。
- 旧v4包按原形状精确回放；不修改已发请求、原响应、失败和费用。已捕获但无计量的HTTP400继续保留未知费用占用。

## P333-X100：多平台公开PDF与partial轮次恢复

- 来源下载支持公开HTTPS PDF，保留公网目标、重定向、大小、完整性和原子写入保护。
- 同原子轮次恢复按精确身份复用partial查询与已完成筛选；原平台失败和未完成工作继续保留，不重置计数或费用。

## P333-X98 / X99：检索义务与来源关联修复

新研究默认先Topic检索，再完成实际技术来源依赖的原子补搜；工作台只投影摘要。新Linker分别冻结Atom/Statement端点，未发表来源草稿复用既有两槽纠正。旧合同、响应、失败和费用保留；工程前驱允许有证明的新任务复用原草稿与已完成抽取。

## P333-X97：到实验计划评审即停（离线验收）

- 优先 DFS 与批次新增 `research_plan / plan_reviewed`，首个精确合格且独立评审完成的 Plan 后停止，保留候选和原费用。
- 设计权限拒绝实现、资源/环境准备、Backend 和 subject 副作用；现有准备权限保留。
- 工作台显示停止目标及本次/历史交付来源；暂停/停止不会被旧树终态误计为本轮成功。
- 先单题后双题固定响应工程闭环通过；真实模型、实验和科学有效性未验证，原暂停课题未恢复。

## Framework主线收敛（离线，未部署）

- 当前发行包只保留`edara-framework`入口，删除旧执行树及其专用工具、配置和测试；旧源码、冻结包和科学证据继续保留。
- 保留原恢复判定和累计次数，将必要纯规则抽入framework；没有新增调度器或恢复系统。
- 同run维护新增原冻结源码字节认证，清单须匹配原source身份，跨源码必须提供原包位置；科学变更限制仍执行。
- 文档区分当前路线与冻结历史，Registry区分当前引用与历史验收；新增独立起点、覆盖审查、记忆和恢复的组合fake验证。
- 本轮不恢复真实run、不开新科研轮、不调用外评。

## X43 独立科研新建维护

- 新增显式independent_research入口，仅允许空workspace/无前驱，使用新campaign预算和新A/B身份；同scope后续工程恢复仍保留自己的成果。
- 原准备工具支持无前驱与独立命名目录，用本次新解析和原生control生成零发送初始wire预览，不回读旧请求。
- 外评额度0标disabled而不阻止生成，实际账本仍禁止外评发送。
- 材料模式Reviewer祖先遍历停在激活边界，修复第60次首次模型发送前的历史候选越界。

## P333-X43 与X42首次投递维护

- 原X40新增显式材料起点与稳定validation_scope：首轮只激活来源/解析，原公共问题、subject、费用和unknown保留；后续工程接续保留scope新成果，不重复清空。
- 原检索义务先于提取启动，任务包和提交共同检查本scope实际搜索；旧生成科学记忆和历史搜索不冒充本次答案或探索验收。
- 常规/压力摘要保护未首次投递的完整AI/tool批次，实际context_capacity才触发压力。来源、制品和包共享实际worker wire校验，累计已投递材料可复用。
- 新Reviewer配置恢复131072输出；原模型/价格/low thinking不变，端点未经本轮实测。离线验收及零发送准备不授予真实启动、外评或预算增加。

## P333-X42

- 已结算、精确绑定的截断Reviewer原raw可进入原范围工程反馈；不拼造正式稿，同缺陷不刷新原纠错机会，unknown与正式科学负评不放行。
- 模块对象与引用不相交时由原ToolStrategy反馈，真正缺读仍要求实际新读取；程序不替模型修改科学映射。
- 重复候选和原审查列表无损共享，容量压力提前复用原记录摘要，完整AI/tool批次外置并可回读。原冻结包、费用与未知预留保持。

## P333-X41

- 新冻结环境可显式启用科研覆盖契约，沿原提取回执、六维覆盖和候选/终审 rubrics 绑定实际探索、具体机制模块、逐字段主张与最近邻知识增量。
- 精确复用兼容历史搜索，不复制费用；缺口继续使用原补证、增量提取和独立评审。核心准则不能以 N/A、deferred 或研究标签绕过；新假设保留完整验证义务。
- 旧冻结运行和原科学结论不重写；首次交付仅离线验证。后续由X40兼容工程接续在新冻结环境启用，真实覆盖见计划与pilot记录。

## P333-X40

- 后段兼容计划扩展综合anchor、已审gap_resolution和精确候选；原问题、材料条件、版本依赖及审查范围保留，新X41资格仍独立核验。
- 未提交Reviewer纠正沿原机会和剩余scope跨工程后继延续；unknown按原subject保留局部阻断，不能换task重采样。授权本地只读批次参数错误整批零执行，经原ToolNode反馈，不填补科学字段或ID。
- X41历史检索在兼容准备/创建中提前核验；旧task JSON不被当前默认值误判，旧候选类型仅由原HTTP派生元数据。原失败、列表、哈希及scope不改，真实授权或科学字段差异仍拒绝。
- 现有live创建/交接事务可按封存证明复用兼容的解析、来源筛选、提取和独立来源审查；明确原版本、读集、依赖、判决适用范围及历史异议。
- 前驱已有正式科学成果时，准备入口拒绝未配置接续的空分支。恢复不复制旧执行checkpoint、操作或计费，不给新Reviewer预填读集；局部失效保留历史并重开受影响工作。
- 来源科学列表工具明确返回JSON文本，空排名仍为`[]`，不再被当作非文本content blocks；原数据、排名和科学Gate不变。

## P333-X39

- 历史未提交审查的工程失败不再永久锁定新对象的首次独立审查；当前反馈、未知发送、科学结论、来源Gate及累计补证机会保留。

## 实时只读采集修复

- 活跃数据库不再由空WAL推断不可变；采集和准备复用正常只读锁与事务，备份不请求源库checkpoint。冻结源码与科学准入保持，采集器哈希可审计。

## P333-X36 / X37 / X38

- 摘要格式失败通过原记录调用边界反馈纠正，保存每次原响应、费用及操作身份，所有实际操作进入消费。
- Policy 可在一个原生响应中请求多个授权记忆读取，串行执行、逐项回执；严格参数类型避免字符串布尔值误触付费摘要。
- acquire/extract 的缺读引用进入原生 ToolStrategy；精确补读义务在 checkpoint 和 MandatoryContext 保留，摘要后仍可见。再次缺读必须有实际读取进展，最终读取与科学 Gate 保持。

## P333-X35

- 修复provider整次截止超时泄漏裸异常：原unknown账本及预留保留，以既有任务内异常阻断该任务，独立合法工作继续；不增加重试、不改写原响应或冻结运行。
- 为新冻结配置增加明确 opt-in 的 HTTP 前连接故障有界恢复，重用现有 host、操作身份、attempts 和资源等待。
- 显式暂停分支交接可以核验原 `not_sent` 连接等待，不再要求为该等待伪造 failure；旧分支、费用、预留及 checkpoint 保留。
- 用户已授权常规工程问题自主修复和继续，预算、未知请求及科学准入仍是原边界。

## P333-X34

- Policy 函数参数 schema 明确顶层 `type=object`，原 oneOf 分支、合法菜单及准入校验保持。
- 新 live 原生模型/摘要 operation 在发布和预留前检查已声明函数参数的根对象类型，复用 `invalid_model_tool`；历史请求核验和原失败重放保留原字节，不受新准入规则影响。
- 修复后通过既有暂停分支交接单次继续，保留第51/52次的原响应、失败、费用及未知预留。

## P333-X33

- 显式 `handoff_paused_predecessor` 模式允许无所有者、无在途发送或运行作业的工程暂停分支交接；已保存响应但未确认费用的操作保留预留，真正未知发送不获得该资格。
- 准备与实际创建复用同一前驱资格检查，创建事务原子保存交接证明及研究绑定；旧科学制品不自动成为新 run 的当前证据。
- 记忆提示明确允许本 workspace 的授权研究历史，隐藏目标、外部答案及私有外评继续隔离；原科研问题身份保持不变。

## P333-X32

- 在现有图、checkpoint和调用账本内接入原生 LangGraph Store，提供来源绑定、角色过滤的跨任务记忆与按需摘要；旧配置缺省不启用。
- Policy 可检索、回读后提交决策；实际请求、工具结果和完整观察绑定，正常并发变化走 stale 重观察，结构参数错误返回未执行的反馈。
- Proposal 包冻结必读集合与可选历史目录，保留反证/finding/依赖闭包及实际读集校验；Science 原必读范围不变。两类 worker 均接入记忆工具，工作摘要外置完整原消息，提供精确内容地址回读。
- 历史来源异议与修复后继保持可追溯；盲挑战和私有外评隔离；缓存不迁移费用，不借新task重发unknown。

## P333-X31

- format repair 由冻结配置控制次数（1–8，默认 5）；每次新 operation，旧失败保留，内容 Gate 不变。
- 原稿已具备修复资格时，后续非 JSON 纠正记录为失败 attempt，在原次数和预算内继续反馈；原稿资格检查不变。
- 已持久化的 Policy `illegal_action` 恢复原交接，accepted attempt 重放原响应；验证范围和最终源码绑定见 X31 验收记录。

## P333-X30

- candidate check 的完整裸 assessment 现在可无损包装为 ProposalDraft；缺失科学字段仍拒绝。
- 第 46 次候选检查的 schema 错误是直接证据；29 项输出契约测试通过。

## P333-X29（已撤回）

- 曾尝试移除 check_candidate 的 review_submission_feedback；该字段是候选 Reviewer 自身纠正反馈，现已恢复，X29 为 retired。
- 当时的字节下降只属于被撤回实现，不能作为当前投影正确性证据。

## P333-X28

- source review 与 candidate check 的模型可见 package 排除 acquisition_outcomes 作者工作记录；来源、spans、author reports、checklist、反馈和 rubrics 不变。
- 第 45 次 review12 的 748,884 bytes 上下文离线降至 481,694 bytes；15 项测试通过，未发送新模型调用。

## P333-X27

- summary 调用限制为最多 700k bytes 的最新完整工作历史；超出部分用 omitted 元数据表示，tool receipts 和科学上下文不变。
- 第 44 次 acquire summary 的 1.38MB 超限是直接证据；14 项上下文/summary 测试通过，未发送新模型调用。

## P333-X26

- candidate check 的模型上下文排除 acquisition_outcomes 作者工作记录；保留候选、证据、条件、反证、rubrics 和全部存储内容，其他 worker 不变。
- 第 42 次两个 check 上下文离线重建由 611k/724k 降到 376k/489k；未发送新模型调用。

## P333-X25

- 候选修订错指其他候选时，worker 获得一次精确原候选 ID 反馈；第二次仍错才 `revision_scope`，不改变候选内容或审查。
- attempt 分类在科学 blockers 与 `unbound_source`/`revision_scope` 等提交级失败共存时归为 `scientific_rejection`，不再误报 indeterminate。

## P333-X24

- acquire/extract worker 引用未读 screening span、未授权 source 或漏 required span 时，获得一次精确 ID 反馈，可在原 worker 内 read_span 后重交；第二次仍缺才 `unread_source`。
- 不删除 screening、不接收未读来源、不新增事实；原有来源 Gate、review 和预算规则不变。

## P333-X23

- review task 默认最多接收 4 个独立 not_reviewed 对象，按 artifact_id 确定性分批；其余对象保持 pending，不裁剪来源正文、required spans、counterevidence 或对象内容，不降低逐对象审查 Gate。
- `review_batch_objects` 进入冻结 LiveRunConfig 和 execution preview；这是容量适配，不改变科学范围或预算。

## P333-X22

- `review_shape` 的完整 review 重提（`correction_of=null`）拥有自己的一个格式纠正；原任务已用机会不刷新，`correction_of`/中间 ancestor 的已用纠正仍阻断，synthesis/extract 路径不变。
- 内容保持校验不变，不能借格式纠正补写 verdict 或改变科学内容。第 36 次任务 6 的 `format_repair_exhausted` 只解除 lineage 误继承，不等同于修复其缺失 verdict 的科学问题。

## P333-X21

- paused 的 settled root Policy 工程失败可作为新 Proposal attempt 的显式 historical predecessor；`prepare` 与 `bind` 使用同一只读资格证明，不再分别只接受 stopped 与特定截断失败。
- 旧 run 保持 paused、原响应/费用/审查/制品不变；成功交接只在新 run 事务中标记 historical/current。科学拒绝、no-action、unknown、未结算操作、pending task 和 active owner 不获得交接；截断仍必须走原强证明。
- 不导入旧科学制品、不刷新预算、不改变科学 Gate；第 36 次仍需完整冻结和零发送检查。

## P333-X20

- 完整 JSON 的 Policy 结构错误在 live Proposal 运行中获得一次同范围反馈重提；解析、截断、工具调用、授权、实际输入完整性和传输缺陷保持原路径，合法新稿仍按原契约准入。
- `DecisionDraft.coherent` 与 Policy 结构诊断共享结构化冲突来源；进展只认同一 action 内的严格结构缩小，未知字段改名、措辞和诊断顺序不刷新机会。
- B 历史与纠正绑定同事务写入，沿实际绑定链跨中间车道比较；重放按 operation/内容校验，断链、循环、身份冲突拒绝。`not_sent` 纠正只经新的显式调用重发该未发送操作，已收到原响应不重发；unknown 仍禁止盲重发。没有新增调用次数上限、预算刷新或旧 run 改写。

## P333-X19

- 补齐候选／比较／终审的同范围反馈错误分类，用校验器错误清单测试防止新增错误漏接；分类消费冻结环境的同一清单。
- 同时反馈来源声明和接收条件引用的多个独立错误，保留原判断、首个准入错误、纠错身份、预算与全部 Gate；损坏的冻结绑定仍阻断。

## P333-X18

- 新 live 任务改为按共享金额预算控制模型／工具工作，取消任务、祖先作用域和原生图的任意次数硬上限；使用显式 null／零计数标记，不用更大常数替代。
- 纠错继承剩余金额和无次数上限状态；原费用、unknown、速率、科学 Gate 与重复缺陷身份保持。旧冻结运行不改写。

## P333-X17

- 候选评审输入明确单材料空组合和真实字段路径；无效审查增加聚合结构诊断，不刷新原纠错机会或预算。
- 单轮分类使用冻结环境的当前只读状态，区分历史失败、当前阻断、完整成功、未结束和证据不足；既有 loop 对新增状态停止返回。

具体实现提交、验收状态及回退依据见 [Feature Registry](evaluation/manifests/feature-registry-v1.json)。下列条目描述能力变化，实际测试和真实研究结果见 [评价与验收](evaluation/README.md)。

## 当前开发

- **P333-X11**：Policy 可派发绑定原失败回复及剩余额度的审查重提；单候选有效负评立即开放修订，比较和终审阻断必须有明确问题与位置。完整原稿、原文和历史意见进入实际上下文，盲挑战保持独立，当前有可准入工作时不开放普通 stop。工程检查已通过；真实 Proposal 与外评结果另行记录。

- **P333-X7-W3**：授权文档内不存在的本地段落ID可通过整批零执行的工具错误回执交给模型自行重选，原调用预算不变；真实越权、取消、依赖失效和资源耗尽仍拒绝。修复第25次提取在参数错误后无法接收反馈的直接阻塞，不修改原失败或科学Gate。

- **P333-X10-W1**：允许有明确用户授权的上游模型规格作为容量依据；授权与来源随请求冻结，预览不冒充端点已验证。按GLM官网补齐AutoDL Reviewer和judge_b配置，仅零发送检查，不启动run。

- **P333-X10**：将旧 `max_available/v1` 的完整输入、共享上下文、最大输出、整数费用和随输出变化的超时适配到全部 live 角色。新请求规划与预留原子执行，原请求按保存预算重放；任务包、摘要与中间适配层不再追加小额度。增加现有 `live-preview` 的历史完整请求零发送预览，保留旧固定配置兼容、未知预留、24/6/30 USD 分账和调用／工具限制。本轮不启动新 run。

- **候选引用与返工准入修复**：候选／修订候选的实际输出契约和本地验证共用当前授权的 atom 与 statement／relation ID 集合，不自动替换错误引用；来源 review 菜单与准入统一科学失败范围，独立候选失败不再让绑定返工变成普通审查。与受控回读批次的联合工程证据绑定 `26dd697`，科学结果继续由真实运行单独记录。

- **P333-X7-W2**：原生模型可提交有界本地读取批次，整批权限、参数、调用身份和原工具余额先原子核验，再由原 ToolNode 执行。非法混合批次与多份 final 仍拒绝，批次错误链保留；旧 run、单行动 JSON 协议、科学 Gate 和累计费用不改写。
- **P333-X3-W1**：保留纯数字页面及表格的来源语义，对混合页面文本增加逐 provenance 的保守数字来源证明；真实 OCR、混合或无法完整证明的文本仍保留不确定标记。解析身份绑定 wrapper 字节，新旧缓存隔离；科学 Gate、Policy 返工和历史 run 不因本修复改变。工程验收绑定 `dcab771` 联合冻结：最终解析源码 41 项单测通过，另有 6 项组合检查和五篇 PDF 离线预检；两版累计 82 次执行不表述为同版全回归。
- **P333-X7-W1**：来源 Reviewer 接受不确定原引用而遭提交拒绝时，保留失败与费用，向 Policy 提供原响应／材料绑定的一次独立 review 返工或停止选择。持久 package 消耗返工机会，继承金额、调用、工具和格式修复额度；真实后继审查提交后才解除目标路由封锁，insufficient／rejected 继续原补证链。来源 Gate、科学 verdict、其他失败及旧 stopped run 不被改写。
- **P333-X7，冻结验收后的定向修复**：新 Science／Proposal 输出显式声明来源筛选 `basis/span_ids`，区分实际回读与目录排除，并保留 Reviewer 的不可得相关来源缺口。声明缺失或矛盾使用 `invalid_source_screening` 拒绝，不走格式修复；不改历史解析默认、旧 run 或原科学提交检查。原阶段 7 验收仍绑定 `9d07fa4`，本补丁另做定向验证。
- **P333-X8，工程验收完成**：登记框架与领域职责、旧执行链隔离、工具扩展边界和真实能力缺口；独立环境验证暂停／恢复，`26dd697` 第 16 次终态完成一次一致性检查与零新增调用重放。科研失败、未处理重审及旧未知预留保留；没有完整真实 Proposal 或外评结果。
- **P333-X7，工程验收**：补齐冻结源码的材料、运行预览、只读诊断、外评资格／隔离、六请求分母与费用边界证据；历史 74 次工程修复测试与本轮专项批次分开报告。真实 Proposal 和外评结果不由离线验收推定。
- **P333-X7，实现内容**：多 PDF manifest、run 隔离的不可变导入回执、共享全文额度和完整 Docling 回读；作者逐来源筛选与独立六项材料覆盖审查；综合后按缺口补证及按候选／依赖重评；已有 PDF 的正式回读再提取与位置分页；只读 `diagnose`、材料协议投影、六项外评分母和明确的预览授权边界。摘要只接受 working_summary，引用历史与工具回执由程序维护，非法响应和费用保存后拒绝；执行工具参数保留原错误链。第 11 次失败原样保留，用户已授权新冻结真实尝试，DeepSeek 正常时恢复生成／摘要与 GLM 独立 Reviewer，自动接续继续暂停。

- **P333-X6 / P333-X6-W1**：新增 v6 报告快照、主张和数值绑定、独立报告审查、离线 Markdown／PDF 编译及原子交付；真实 Proposal 通过统一模型工厂、原始响应归档、共享预算和独立外评入口运行。Policy 契约绑定当前合法行动，科学 final 契约绑定任务类型，单行动 JSON 协议接入原 typed tools。明确连接阶段失败与可能已发送后失败分别记账，不自动重试或改写历史未知记录。工程验收、真实产物与外评状态分别记录，尚未获得合格真实 Proposal 的尝试不计为生成成功。全文额度按 campaign 内不同完整 PDF 计数，失败和重复获取保留但不增加全文数；目录仅含位置元数据，正文和表格单元格须通过正式回读进入读集。 Reviewer 获得逐对象来源覆盖要求；Crossref grant 项目题名与原类型正确保留。文献 429 冷却与原响应同事务记录，等待不占费用、不自动重试，历史未知请求不按异常文字解冻。用户明确启用时，免费公共 GET 的已确认本地关闭仅释放账户槽，保留未知与费用，并禁止原请求换身份重发；历史停点需独占锁和明确授权证据。

- **P333-X5，工程验收完成**：v5 新工作区增加实验／分析规格、代码和资源清单、采集前承诺、真实本地 Docker CPU 后端、本机 HTTP Subject 夹具及独立复算。执行事实、数据有效性、计算核验和科学观察分开保存；未知发送不重发，原始负结果与费用保留。技术修复按谱系最多两次，科学反馈继承阶段 4 原修订额度，结果知情分析另存新版本。新增资源准备／检查及 Study 查询入口；最终安装包八场景、预算场景及零新增调用恢复通过，回归失败和定向补验分别记录于阶段 5 工程 manifest。科研模型仍为 fake，实际付费为零。

- **P333-X4**：v4 工作区接通两个独立候选、有向条件与组合审查、共同评估及 Policy 精确选择、Method／Plan 与十四项终审。候选修订和联动返修分别绑定一次额度；补证、过期输入、取消和科学回溯保留原记录及费用。新增 Proposal 查询入口与离线 profiles，实验状态保持 `not_run`；工程结果见阶段 4 验收记录。

- **P333-X3**：v3 工作区增加完整 PDF/Docling 解析、来源消歧、准确段落与表格回读、逐项独立证据审查、显式 Jev 选择和框架工作摘要。补证按问题版本与实际来源检查依赖，问题仅在独立解决判断与显式 Policy 决定后关闭；阶段 2 共享资源和恢复机制继续使用。远端服务与科学模型仍为 fake，不代表科学质量验收。

- **P222-X8 / X9**：续接继承源尾部失败、祖先费用、生成子预算和唯一 writer。新增显式版本的机制组合前提检查、实际比较绑定、实质修订和下游验证计划；按目标判断补证进展并复用仍有效的相同输入制品。Review 的补证复用有界请求与依赖失效。三臂六输入诊断及费用预览只完成离线验收。当前真实案例停在候选生成结构错误，未交付 Proposal 或外评分数；工程验收不代表科研或效率收益。
- **P222-X7**：新增显式启用的条件参与方案设计：共同研究问题、一次生成两个候选、独立比较、最多一次针对性修订及选中候选的下游条件消费。研究方案交付包含方法、实验计划和独立 Review，保留开放问题并明确实验未执行；旧完整运行的完成判据不变。新增固定文献全文适配、目标答案隔离、两模型家族外评与独立 30 USD 预算边界。修复该配置已冻结的精确模型别名识别、固定文献与原生规范化标识的匹配，以及版本化作者的 payload 路径说明；不扩展允许来源。首个真实案例因问题综合的格式修复输入超限而暂停，尚无可评分 Proposal。工程验证与单例真实结果分别见 [评价与验收](evaluation/README.md)。
- **P222-X6**：新增准备数据来源绑定、Subject v4、明确多 Agent 成员的概率 registry v2，以及保存首轮结果决定后暂停的研究边界。所有开关用于新任务；旧请求保持原语义，真实验收状态另见工程记录。
- 方向控制退休证据来源节点时，原子保存派生 Evidence 失效版本，保留历史来源与关系。完成证据到 Proposal 的入口路由已修复并保留旧菜单语义；真实新尝试已完成 Proposal 证据绑定，正式实验仍在验证。
- prepared Subject 资源作者使用冻结科研约束及数据契约；检查 v2 分批遍历同一搜索的未尝试候选，保留失败、原每批数量、累计预算及 v1 重放语义。
- 检查 v3 为零字节瞬时连接失败增加一次有日志的重试；保存两次原始回执，按 attempt 重放，并保留 v1/v2 行为。
- 检查 v4 向 Policy 显示准确的剩余候选与下一批；选择作者 v3 可显式请求继续检查，旧停止决定和旧请求语义不变。
- 准备环境 v3 在同一输出挂载暂存 binary wheel 安装，保持原资源限制；旧 v2 安装超时可经 Policy 明确恢复一次，旧失败与安装程序继续按原版本重放。
- Hypothesis v3 明确 Rubrics 响应外层与 payload 路径根，为保存的 v2 外层路径错误提供有界的新契约恢复；保留原科学内容、验证器、失败与旧提示重建。
- Method v4 明确披露既有准备数据上限 1 MiB／256 项，并仅对已证明的旧字节上限错误提供一次契约恢复；原科学验证条件及历史请求不变。
- 前置 engineering stop 下，已由 Policy 选中的 Method 格式修复按原请求归属和 node blockers 进入执行；保留 v18/v19 冻结菜单与执行语义。定向检查通过，真实执行因用户暂停尚未验收。
- 修复连接等待跨过计时边界时的负数 sleep；沿用原截止时间、未发送请求身份和费用预留，不增加发送后重试权限。
- 修复完成证据到 Proposal 的菜单入口，保留历史菜单重放。prepared Subject 资源作者 v2 接收冻结科研约束与执行契约，并使用来源绑定的搜索投影；旧 v1 请求继续按原版本重建。首轮真实实验仍在验收中。

- **P24-X64**：新修复上下文提供实际解析文档的哈希、错误位置和片段；科学修订呈现请求已绑定的完整关联材料。旧上下文按原版本重建，历史响应和失败计数不改写。
- **P24-X65**：前置科学问题支持作者与 Reviewer 定位澄清、举证、资源请求和联动修订；有限往返后使用独立模型调用裁决。最终整体 Review 复用唯一 final 阶段，可记录有出处的非阻断局限，不能代替作者缩小正式主张或豁免硬 Gate。
- **P24-X66**：新增最多两个 topic 的原生批量进程入口、独立 campaign 记账、跨进程账户请求队列与重型准备槽。等待不创建发送尝试；共享冷却、异常进程占位回收和单 run 暂停保持隔离。

- **P24-X23**：显式合法 open gap 的新提取可保存空证据观察，集合 v2 仅允许空声明和空关系；零候选关系评审不调用 Reviewer，返回 inconclusive。保留既有有效图、完整 coverage、原连续无新增停止规则及开放缺口，旧 Skill 和失败证据保持原样。实际验收状态见 Feature Registry。

- **P24-X22**：跨版本恢复预览和后继分支冻结完整 Skill 清单，resume 与新调用核对分支清单；旧任务根和历史调用契约保持原样。预览共用运行装配规则且不创建外部资源，旧预览须重新生成。

- **P24-X20**：单缺口补证范围贯穿提取与关系评审，保留范围外历史关系及完整科学覆盖检查；旧调用按原版本审计。
- **P24-X21**：增加陈述提取完成、关系图构建完成两个稳定中间点，旧检查点身份不变；完整历史重放按事件共用固定只读视图，保留全部校验。与 X20 的离线验收保留首次全量六项失败及修复补验，不代表真实设计已完成。
- 修复分批及摘要调用在发送后中断时的替代准入：保存的请求与 capsule 保持原样，在已验证相同请求及替代授权后，按当前状态核验工作、材料和路由约束。保留未知预留、已保存结果和科学 Gate。
- **P24-X18，工程验收完成**：按批准方案实现发送前连接自动等待最多 600 秒、恢复策略 v2 最多两次同输入研究调用替代（5、30 秒）；v1 保持显式恢复。旧 run 在独立 continuation 追加授权，原配置、失败、未知预留和共享 campaign 费用保留；Subject 未知调用不自动重采样。
- **P24-X19，工程验收完成**：增加持久的 resume --until design_ready 边界，设计卡就绪后在 Subject 发送前暂停；stage release 绑定当前执行卡和 StateRef。检查点仅为同一有效卡、生产执行/StateRef、有效依赖且当前 oracle 支持的设计继承放行，否则保留停止条件并清除旧放行；子分支始终 paused。原工程验收范围仅含恢复实现、离线验证和只读预览；随后真实续接单独记录，不追溯更改原验收范围。全量与定点补验分开记录，见 [验收制品](evaluation/manifests/p24-x18-x19-recovery-acceptance-v1.json)。

- **P24-X17**：增加解析、原子评审、证据就绪、设计就绪和完整采集五种稳定检查点，以及后台持久暂停。跨版本继续通过影响声明、兼容预览和完整重放，在独立目录建立暂停的执行分支；原始引用、失败和共享 campaign 费用保留。第一版保持配置、存储和 Skill 契约兼容。
- **P24-X13**：Jev Decisions 参与自由选段，冻结完整候选和批次，记录评分、身份、费用及下游消费；完整章节读取保留全部内容。
- **P24-X14**：采集前检查分析参考实现支持能力；权威 expected 由固定代码生成，不交给模型或代码 Reviewer。
- **P24-X15**：显式追加供应商费率或返回别名，保留原账本与历史调用；支持冻结 AutoDL Reviewer 配置。
- **P24-X16**：证据提取显式绑定全部有效解析来源；定向补读绑定其选定来源，避免隐式只读取最近一次解析。
- 上下文列表优先拆分与续批，成功响应复用；未知研究调用恢复先检查冻结授权、替代次数和预算。Policy 材料选择使用已展示的目录 ID。
- 补证按历史累计 accepted pair 判断进展；无新增不重置评审预算，不复活失效 Evidence。

## 历史里程碑

| 阶段 | 当时完成的工作 |
|---|---|
| P24-X12 | 四源发现、provider 健康、缓存、有界检索与补证 |
| P24-X11 | 动态输入预算、受审摘要、列表拆分续批与整体覆盖检查 |
| P24-X10 | 唯一 StateStore、增量检索索引、固定历史、局部修订及同版本逐调用恢复；当时验收截止联合设计评审 |
| P24-X9 | API 采集、分析、独立复算、结果评审与可选论文链 |
| v2 迁移 | src 布局、精简依赖及旧执行器/Store/命令入口清理 |

历史阶段的能力限制不作为当前禁止条款；当前行为以架构、操作文档和已验收实现为准。

- Expose source dependency owners and prevent unchanged inherited blockers from consuming child-author calls; retain repair-progress diagnostics.
- Batch up to four same-target cross-relation Critic packets through existing R2 calls and bounded field recovery, preserving per-relation judgments and original prepared requests.
- Separate Topic admission from worker capacity; preserve ordinary pauses and report request activity independently of scientific stage progress.

### Native delivery integration repair

- Validate admitted evidence against complete bindings rather than a paginated display.
- Retain explicitly deferred, quiescent Reviews during human-authorized full delivery; preserve uncertainty, charges and negative findings.
- Carry exact delivery answers and ownership through receipted source-repair successors without reviving terminal parents or granting budget.

- Complete delivery now rebuilds structurally obsolete downstream drafts after upstream revision; native zero-send recovery preserves and retires the old prepared request before reselecting the missing stage.

### Native benchmark round integrity

- Preserve v2 comparison authority when opening native research rounds and validate same-scope mandates before Policy dispatch.
- Accept explicit benchmark `plan_delivered` targets and require independent final Plan Review for new benchmark deliveries, retaining negative judgments and historical draft-delivery semantics.

### Scoped references and reserved final Review

- Bind optional portfolio/comparison problem references to the exact Offer schema and provide bounded original-offer correction diagnostics.
- Explicit new `budget-reserve/v1` executions preserve the existing closing reserve for a complete current design and independent final diagnostic Review, while retaining source gaps and scientific rejection.

### Exact Plan routing reference recovery

- Declare Plan Review conflict-reference aliases and locally interpret legacy packet-bound aliases without resampling opinions, resetting correction attempts or releasing held charges.

- Keep historical field-repair normalization stable after local projection extensions; permit only bound source-repair successors for failed explicitly frozen reserve closeouts, retaining the original terminal failure and cumulative budget.


- r22 follow-up (in progress): add opt-in mandatory-action engineering stops, count novelty searches by owning action job, and scope isolated failures to candidate/evidence targets. Preserve scientific and source-alternative paths; no live validation claim.

- Opt-in routing v2 narrows editable-field names and connects citation-only route gaps to original Reviewer reference-completion slots, preserving negative findings and original responses.

- Add optional atomic control-cost reservations from original attempt liabilities and execution-level stagnation checks independent of light-mode audit signals. No real run started.

- Add opt-in minimal-scope-audit/v1 dimension checks to native startup, preserving legacy audit contracts and bounded revision.
