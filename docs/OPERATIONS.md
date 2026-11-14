# 操作、恢复与安全边界

## 分阶段整改验证

后续真实验证中，`ideabench_run` 与 `aiib` 入口默认将 `rubric_policy` 设为 `stage-rubrics/v9`（支持显式指定 `v1..v8`），并显式冻结既有的 `bounded-design/v2`、`minimal-scope-audit/v2` 与最终独立 Review；若启用下一代设计监督与路由闭环，则显式冻结 `research-design/v3`（自动联动 `design-repair-routing/v4`）。依次核查开题、首份有效 Idea Review、首个 Method 和最终 Plan Review；单审稿人模式下校验 `require_cross_family` 与 `author_model_family` 跨家族隔离。开题检查原始用户约束及最小主问题，Method 检查关键验证是否由实际预测决定。所有继续沿原身份使用原生控制。首次启动和每次检查点恢复都运行同一个观察器，每分钟保存快照，并在该段退出时保存最终快照。资金边界使用既有 $7 总额、$2.50 收尾预留和 $1.50 内含控制上限，启动前另行授权并核实账户和绝对截止。原始结果与回放结果分别保留。

## Design oversight engineering closeout (2026-11-13)

Historical structured-output/v1 author contracts cannot purchase fresh model-based shape repairs. Existing valid correction receipts remain readable; local processing and already captured responses are retained. This closes the pre-existing three citation-contract regression failures without changing old calls or charges.

New-run capacity configuration uses the existing max_available/v1 conservative wire-byte policy for model profiles previously using max_available/v2. The old v2 input token count is explicitly unverified and may send oversized correction packets. Conservative preparation rejects oversized inputs before dispatch; the byte bound may reject inputs that would fit actual tokenization. Do not silently omit mandatory material or change an existing operation's frozen profile. Provider context-error recovery remains on the existing bounded R2 path with held costs preserved.


## Opt-in design oversight

For a future, separately authorized new run, freeze:

```json
{"protocol":"candidate-comparison/v2","initial_candidates":2,"max_candidates":3,"repair_limit_per_lineage":2,"oversight_protocol":"research-design/v1"}
```

Use the existing idea portfolio configuration entrypoint. New startup responses must explicitly declare stage question indices and necessity reasons. Third-candidate permission still requires two supported duplicates. Novelty-specific search offers bind an exact Idea version and lineage; at most two allocated search jobs per lineage are allowed across revisions. Attempts/recovery reuse that slot and all costs remain charged. Existing search bounds, closing reserve and authorization still apply.

Observe comparison novelty separately from scientific qualification and delivery. A variant is not proof of an independent direction. An unavailable comparator is an engineering fact, never evidence of novelty. Old comparison packets cannot satisfy the new Method gate. Final limited delivery does not override this gate or certify unresolved scientific findings.

Design-only approval does not require acquired GPUs, installed code or unperformed experiments. It does require defined comparisons, measurement and outcome rules, or grounded prospective selection procedures. Unknown effect sizes may be handled with a defined pilot/exploratory design; test outcomes cannot be used to invent thresholds afterward.

The implementation is offline-validated only. Three historical-output regressions were reproduced at fd2da690ce and subsequently fixed by denying fresh legacy-author rewrites; retain the original failure record. This is not a full-repository regression claim. No new paid run, historical resume or experimental execution is authorized by these instructions.


## candidate-comparison/v2 的新运行边界

新建下游稿件尚无 target version 时，offer 的 problem 目录按其明确父版本的 family 构造，与编译后 decision 的 family 保持一致；不依赖研究树必须已有单活跃版本。仍只允许该 family 与 topic 的问题，不扩展到其他候选。准备新探针时分别核验这一作者入口与保存 raw 后的无重发恢复；旧基线失败、响应与费用保留，修复后的测试另记。固定 HTTP 测试还须处理当前 `cross-relation-review-batch/v1`，不能把 fixture 不识别批量输入造成的异常当成真实 provider 故障。

显式提供 `idea_portfolio: {"protocol":"candidate-comparison/v2","initial_candidates":2,"max_candidates":3,"repair_limit_per_lineage":2}`；CLI 沿用 `--idea-portfolio-config`，Policy 冻结同一对象。未配置的单路运行与显式 v1 不自动切换。比较角色沿用独立 `portfolio_review_model_config`，真实调用角色为 `research_candidate_comparator`，必须与 Idea 作者模型家族不同；同族配置在发送前拒绝。缺少比较服务时记录工程原因与新颖性未确认，继续原独立科学评审，不制造比较通过回执。

两个候选比较后顺序 Review，首个 eligible 即选择并继续原设计链。第三个仅由初始两个候选各自有引用的重复判断开放。科学修订替换原 lineage 当前版本并重算比较；候选均重复或修订后均不合格时明确停止。`seek_evidence`、材料准入、证据评估和技术恢复保留原入口与权限。比较输出格式问题仅走原 R2 有界新 attempt，科学意见不得借纠错改判；网络结果 unknown 保留原身份，不盲重发。

只读 progress JSON/HTML 增加 v2 的 `candidate_comparison`：原始比较 packet/result/receipt、回执复算、比较失败、所选 Idea 新颖性状态，Plan 合格列表和费用另列。此处不使用 v1 的 Trusted Yield 或确定性 winner 口径。

r1–r18 保持封存只读，r18 的缺失 output contract 仅在新代码中补齐，不恢复该 run。当前工作仅离线验收；下一次真实探针须另冻来源源码、v2 配置、输入、模型角色、预算和停止规则，单独取得付费启动授权。

## Idea Portfolio 的显式配置与只读报告（X158）

新研究轮次只有在 bootstrap 时显式提供 `idea_portfolio`（CLI 为 `--idea-portfolio-config`）才启用 `idea-portfolio/v1`。配置固定 `direction_target=3`、`repair_limit_per_lineage=2`、`winner_reselection_limit=1`、默认 `novelty_floor=3` 和 `actionability_floor=3`；启用后 candidate target/max 均为 3，未配置的旧轮次不自动采用。live run 的 Policy 执行配置必须同时提供独立的 `portfolio_review_model_config`；缺失或与 Idea author 同模型族时在派发前失败，不回退到其他模型。

Policy 菜单在三个方向已创建、各自 Review 已终止、待修复方向已用完两次修复，并且至少两个候选 eligible 时显示 `review_portfolio`；若此时恰有一个 eligible 方向，允许单候选 portfolio（空 `pairings`）优雅降级，不因其余方向失败作废整题。三方向 operator 必须不同；达到三个 direction 后不能创建第四个，也不能用 fork 伪装新方向。当前方向的修订保留原 artifact lineage。正式 portfolio review 成功后，只有 receipt winner 才暴露 `select_candidate`；选择动作必须复用该 receipt 的原 observation 和候选 head。若没有可信候选或 receipt 已因候选修订 stale，选择必须失败并保留候选、Review、失败和费用。

三方向修完后若零 eligible，或精确候选集的 portfolio review 已失败且没有剩余合法选择，`idea_portfolio` 状态标记 `portfolio_exhausted=true` 并给出 `exhaustion_reason`。此时 `seek_evidence`／`admit_evidence`／`assess_evidence` 扩张 Offer 带 `idea_portfolio_exhausted` 阻塞诊断，Policy 只能使用 `conclude`、`inspect` 与用户决策出口，不得继续用补证空转消耗预算。

已 `eligible` 的候选在 winner 选出前不得被 `revise`/`reopen` 改写；当前方向未审完或仍有修复配额时，创建新方向返回 `idea_portfolio_active_direction_pending`。检索限额或外部源 429/403 耗尽且无可执行检索 Offer 时，`request_user_input` 被 `candidate_source_revision_available`/`independent_work_remaining` 拦截；系统将受限 atom 记为 `searched_bounded`，以 source-bounded 修订（只可引用已检索证据）或直接独立 Review 自动闭环，不再停在 `needs_user_decision`。portfolio 未显式配置 `research_scope` 时，candidate-first round 默认 `max_initial_queries=18`。

`priority-dfs/v1` 与 portfolio 同时启用时，新根 Idea 自动成为 Review 焦点，旧 eligible 根方向保持 active；Policy 也可在探索期于根 Idea 分支间切换。`select_candidate` 成功后树自动把 active 分支切回 winner，并记录 `select_portfolio_winner` 事件，随后才可创建 Method。

第一个候选即使已经 eligible，也不能触发单路模式下的“已有合格前沿，禁止新 Idea”限制。portfolio 在达到三方向前应继续创建不同 lineage/operator 的候选；这里的放开只取消错误的前沿短路，不放宽候选容量、科学 Review 或最终 receipt winner 选择。

`edara-bench idea-portfolio-report --workspace WORKSPACE [--portfolio-id ID] --output PATH` 只读复算 receipt，输出 `idea-portfolio-report/v1`、候选逐项分数、方向组、`Trusted Yield@3`、winner、成本与 recomputation checks；不调用模型、不改变运行。Portfolio reviewer 失败或 unknown 不自动重试；先用现有人工技术恢复入口检查原调用。

Review 绑定按版本内生字段稳定：已完成 Review 不因后续补充检索/新证据而失效；同一版本优先复用最新已完成 Bundle，其次最新可恢复 Bundle。评审后新证据以 `post_review_evidence_available` advisory 暴露，但仍须通过新版本/修订或 `qualified-research-reopen/v1` 进入结论。`atoms.unbound` 非空的孤立 statement 不得进入作者可选证据；未送审的 `source_revision` 仅按最近一次 Review 后的未审周期计数。

选中后先按既有 `plan-repair-routing/v1` 分流：工程失败走技术恢复，Method／Proposal／Plan 自身可修的问题只改自身，缺证据先有界补证；只有独立 Review 明确把阻塞责任路由到 winner 时才上溯 Idea。上溯只能通过原 Review 的精确 `reopen_basis` 修订 winner；修订稿必须重新通过 Idea Review，旧 receipt 随即 stale。系统随后用当前三个候选重新执行一次 `review_portfolio`，新 receipt 记录其取代的旧 receipt 与失效依据。任何 sibling 都必须在新 receipt 中重新成为确定性 winner，不能直接沿用旧选择。第二次 winner 失效时 `review_ready=false`、`reselect_exhausted=true`，Policy 应调用 `request_user_input` 或走已有受限结束路径；不能重复自动重选。

## 证据评估短引用与传输上限（X159）

新的 live `policy_evidence_assessment` 必须使用当前 packet 的 `p1..pn` / `e1..en` 短引用。模型输出只允许 `EvidenceAssessmentWire` 的五个字段；source observation、inference 和 missing evidence 的解释写入 `reason`，限制写入 `limitations`。系统只按同一 packet 的精确映射还原完整 ID，不能接受近似 ID、重复问题、未知证据或额外字段。

证据评估和其字段纠错应使用独立的 GLM profile，`max_output_tokens` 建议不超过 `32768`，传输等待不得超过结构化输出的实际需要；不要复用 `131072` 上限的通用配置。该限制只改变容量和传输，不改变模型、提示、rubric、科学接受、预算或 unknown 处理。若已发送请求得到 `ReadTimeout`，仍记为 `outcome_unknown`，不自动重发；需要保留原 run 并以新冻结身份重跑。

启用 `idea-portfolio/v1` 时，未形成 `selection_ready` receipt 前不得创建 Method。Offer 菜单不显示该动作，最终 `author_artifact` 校验再次要求父 Idea 是当前 receipt winner 且已 selection；只处于 active path 不等于可以推进。

## 已授权模型恢复与批次调度（X125/X154）

批次派发使用原 R2 未决操作与恢复权限判断，不能把 `unknown_hold_microusd > 0` 当作无条件禁止续跑。每一笔未决操作都须由原请求、关闭证明和冻结/追加授权覆盖；尚待重试的操作还须有剩余次数和原 Topic/run/action 预算。未授权、无关闭证明、次数耗尽、预算不足及其他未决操作继续阻塞。已经恢复成功的原操作可保留旧占款并推进后续步骤，金额不释放，失败不删除。此判断只允许 worker 接回原恢复，不授予科学资格。

原 `model-recovery-preview`/`model-recover` 及 Batch control 仍是恢复入口，不修改冻结配置或重建预算。若修复调度代码需要更换协调进程，先用原生 pause 禁止全部相关派发，核实无在途请求及有效 worker，再保存旧进程退出、源码转换与原 registry 身份的证据。只在用户已授权工程续接时，由薄执行脚本调用原生 `monitor_batch`、`close_batch` 接回同一 registry；它们与首次启动复用相同监测、封存、排空和导出逻辑，不重新 bootstrap/create，不自动恢复封存题。记录新的运行源码指纹，保留原 launch/config 与费用；这不是同一冻结源码的一次无故障运行。普通 `aiib-run-batch` 重复启动仍被拒绝。

## 新轮次目标与开题后首步检查（X151）

直接创建研究轮次时，在 preview 请求中显式填写 `completion_target: plan_delivered` 才采用完整交付目标；省略为 `plan_reviewed`。使用原生 benchmark 入口时由冻结配置自动传入。start 必须提交原预览和幂等键；目标变化必须重新预览并创建新身份，不能修改封存轮次。旧预览若因代码更新不再匹配，重新预览，不覆盖原回执。

启动前固定响应验收须串起原生开题、轮次采用、真实 Policy 首步，核对保存目标与执行目标一致，覆盖两个目标、单题和多题。仅验证 bootstrap 返回配置或模型请求许可不够。首步前失败时查看 Batch 的 `error`／`error_code` 及原执行 result；成果导出保留开题材料和原失败，并标注 Policy 行尚未建立，不会触发续跑。

本次仅源码、文档和临时数据库离线验收。真实批次继续封存；下一轮需要另定新冻结身份和付费启动安排。

## 新指导的显式绑定（X149）

待另行冻结的新 run 默认使用 `startup_contract_version="startup-contract/v2"`，可选择 `policy_guidance_version="goal-context/v6"`、`rubric_policy="stage-rubrics/v8"` 及原模型/角色；v2 不使用 `scope_guidance_version`，v1 的历史 `scope-calibration/v2`/`v3` 仍可按旧配置冻结；`stage-rubrics/v7` 与 `scope-calibration/v2` 的历史字节和旧 run 保持不变。原 rubrics 采用接口先预览再保存新绑定；不能修改旧请求的 system/user 或旧 run 的配置。新版增加通用校准与精确上游对照，不新增科研任务、实验要求或评审通过捷径。离线测试不构成真实效果验收。

## 完整交付、题目预算与待答问题（X148、X150）

新执行可显式冻结 `plan_closeout_policy: "budget-reserve/v1"`（P333-X162），仅允许 `research_plan`、`plan_delivered` 与 `final_plan_review_required: true` 的组合。已有 R2 run 余额到达 `budget_stage.closing_reserve` 后，在无未完成动作及未覆盖在途/unknown 的边界，复用 `plan_completion.begin` 追加 `budget_reserve` 事件，记录原配置哈希、budget revision、可用余额与保留额。不新增预算、不清除占款、不覆盖旧 run；历史配置没有该策略时不会自动收尾。这替换了“保留额只限制补搜、修订仍可持续消耗”的新运行策略。

该收尾仅完成当前 source-bound 路线，不能创造另一个研究方向。最终独立 Review 仍由原 ReviewPacket/ScopeProjector 和 R2 构造；诊断性 Review 可记录未完成的搜索与未合格上游，但不把这些义务改成完成。未搜索的最终 Plan 保持 `undetermined`，未合格祖先继续阻止 `eligible`；原否定、搜索缺口和费用一起交付。结构失效、未覆盖 unknown、没有实际证据或没有最终 Review 仍不能交付。

`compare_candidates`／`review_portfolio` 的可选 `problem_refs` 与候选引用一样，必须由确切 Offer catalog 生成 schema。消费者发现未知或类型错误的引用时给出 typed、可修复的字段诊断；纠错锁定原 Offer，沿原 operation 的累计限额记录新 correction，不重采样科学意见。

收尾的动作目录和最终校验共用精确未完成 Review 匹配：回执绑定 job 或 bundle＋version，不以相同版本、等待时间或任意技术失败作为豁免。原生阶段 handoff 的命令回执链可保留原交付答复；任意 mandate 修订、题目契约变化或缺少回执均不能继承该授权。

用户明确选择 `deliver_current` 后，原生收尾可以记录当前路线已停止、无在途或未覆盖 unknown 的未完成 Review。原响应、纠错、费用和未通过结论均保留；同一执行中的旧 Review 分支通过原有作废机制停止派发，已终止前驱的任务不改写。收尾记录列出这些任务，后续作者不会被它们的技术等待重复阻塞，也不会把它们标为完成或通过。普通科学否决、无用户授权的暂停和其他未决工作不能使用此例外。

若收尾本身因工程缺陷终止，先排空并离线修复，再用原 `preview_scientific` 与 R2 后继提交绑定修复源码及原 `deliver_current` 答复。失败前驱仅允许这一明确交付目标的源码修复后继；停下的前驱继续遵守原人工授权契约。多级后继只能沿已验收回执追溯被明确命名的当前答复；已进入收尾时，通过新的树事件重绑定交付所有者，旧事件不改写。题目、原执行的累计费用与剩余额度限制继续适用。

收尾链仍须满足每一层的实际版本依赖。Method 更新后，旧 Proposal 即使仍是自身 artifact 的 head，也不能供 Plan 作者使用；先生成绑定新 Method 的 Proposal。上游未通过评审可以如实带入草稿，`version_superseded` 等结构失效不行。若旧收尾动作已经准备但被 R2 在 claim 前拒绝，原技术恢复入口核实零 attempt、零费用、无 raw 及精确关闭义务后，记录 `unclaimed_closing_chain` 回执，将原步作废并由原 R2 supersession 释放确认未发送的票据；续接同一未封存执行重新选择缺失作者步骤，不重放旧请求。

作者/评审任务的证据身份使用快照中的完整 `evidence_bindings` 验证；界面或材料目录的分页不撤销已绑定的正文证据。缺失、空绑定和 `unavailable:` 仍被拒绝，作者入口继续核对原文与具体依赖。

新配置显式选择 `plan_delivered`；旧配置、旧 run 的严格目标和指导绑定不会自动更新。批次/UI/导出分别查看 `delivery_verified`、`plan_reviewed_verified`、`scientific_qualification`、`review_completed` 和 unresolved；完整交付不代表可执行或科学通过。作者原始稿与原评审一起保留，导出不经模型润色。

查看 `pending_user_requests` 的 question/reason/options，执行代理在线时及时向用户展示，离线时写入状态快照和交接。回答走现有 research-requests responses API，须带原 request、mandate 和幂等键；原问题可用结构化 `answer: {resolution: deliver_current}` 明确选择当前方案交付。没有回答不默认选择、不超时封存。答复写入后到调度器消费答复之前，原执行仍是用户等待；观察器和协调器关闭逻辑均保留该状态，不能仅因 `pending_user_requests` 变空就封存。已核验恢复成功但仍保留费用占款的操作，答复续接复用原操作派发证明；真正未决且无恢复权限的操作仍阻塞。共享容量、账户冷却、账户故障和用户等待在 `waiting_details`/`shared_waits` 中区分；账户故障需操作者处理，暂停不会成为科研否决。协调器中断仍不承诺自动重启。

`source_retry_waits` 保留原下载 job、操作回执、尝试次数和到期时间。正常等待不占活跃 worker；到期后调度器仅在原分支已结束、没有未决操作且仍有次数时续接同一执行。明确访问阻塞或耗尽不能凭时间重发；封存身份不会自动恢复。

如果历史观察器已错误封存，禁止直接恢复旧执行。只有在明确授权工程续接后，才可使用既有 `route_continuation.preview_scientific` 绑定修复源码版本与原用户答复，提交暂停的 R2 后继，再由 `BatchService.adopt_continuation` 接回原课题名额。采用操作幂等，检查精确前驱、回执、静止状态及原预算，不修改 batch manifest；后继还须显式 resume 并重新获得准入。当前契约有效且在后继回执中列出的原 `deliver_current` 答复可授权收尾，未列出、未回答或过期答复不能携带交付权限。旧 stop、费用、评审和 outcome 保留；新的观察/导出目录绑定同一 registry 与新执行身份，报告为工程续接，不能宣称无故障单次完成。

AIIB 状态使用 `batch_restart_allowed=false` 和 `sealed_case_resume_allowed=false` 明确禁止整批重启及封存题恢复；`pending_wait_continuation` 单独表示未封存等待可按原生权限续接原执行，取代含义过宽的旧 `no_resume` 标记。

所有步骤共用原题目累计上限；不设置阶段或收尾配额。每次发送仍核对该请求报价与剩余额度，失败费用、在途和 unknown 占款照常计入。请求报价不够支付时走原 `budget_exceeded`／`paused_budget`，保留部分成果；没有已选科研路线、原稿失效、unknown 未核对或作者有界恢复仍失败，也可能无法形成完整 Plan。不得将短 hypothesis、空模板、失败日志或未审核稿标为合格 Plan。四题新批已收尾：开题成功后因轮次目标错配在首个 Policy 步骤前失败。封存身份不恢复；源头需在新轮次创建时传播显式目标，不能放宽旧轮次权限检查。见 [收尾摘要](../evaluation/manifests/aiib-plan-delivery-r2-closeout-20261105.json)。

## 通用恢复与种子身份核验（X147）

分支隔离自动记录作废回执并释放已确认未发送的共享排队请求，无需停止整题来清理账户队首。正常容量/冷却等待保持原操作，unknown 仍需核对；禁止按等待时长强制解锁。

`edara-bench aiib-prepare` 新增必需的 `--parser-python`，指向已有隔离解析环境。固定 PDFium 子程序只读 PDF 首页与元数据，不联网、不调用模型；题目文献标题/标识无法核实时返回 `document_identity_conflict` 与核对材料，等待人工决定。正式 live bootstrap 及批次启动前用冻结 `parser_config.python` 再核对原文件，不能只凭文件哈希视为论文身份正确。历史批次和材料不自动修改。

## X146：公开来源重试判定（2026-11-05）

来源状态为 retry_ready 时，还需原读取任务已结束且无未决操作，Policy 才重新获得读取动作。仍使用原生最多 3 次公开来源尝试和 receipt 绑定；到期回执只开放一次新的技术尝试，不清零次数、释放 unknown 占款或改变科学准入。观察中可通过 task_failures.public_source_retry 对照原回执、attempt_count 与 max_attempts。

本次仅使用 MockTransport 和临时库验收，没有外部模型调用或实际下载，未恢复已封存研究任务。历史 X145 的三项失败记录保留，修复后的离线结果另行绑定 X146。

## X145 修复的执行边界（2026-11-05）

本次仅离线修复和固定响应验收，不需要模型凭据或外部请求。正常共享容量等待保留原 ticket 并由 BatchService 续接，不封存；worker 退出时先重新读取原生状态。真正未知、明确工程失败仍保存原操作和费用，不重发或刷新预算。

来源修订可在现有 research_task.motivation 中明确提出新动机，并用 evidence_refs 绑定新材料依据。只删输出里的引用不会移除旧 gap 的依赖；新材料版本仍需独立 Review。不修改 rubric 或作者指导来制造通过。该行为适用于未来新冻结运行，旧封存 run 不续跑。

## AIIB 五题开发批次（X144，2026-11-05）

本次五题已全部封存，禁止对这些身份 resume 或重新启动，最后在途调用已结算。10541、4717、82 使用原生 stop 控制；7144、33 由观察器自动封存。33 的原始 waiting 标签保留为故障证据，不代表仍可派发。最终只读核对确认无封存后新请求、无遗留占款；旧 run 的 unknown 未清除或重发。以下命令说明入口能力，不构成下一轮启动授权。

先用 `edara-bench aiib-prepare --source TARGET_JSON --selection SELECTION_JSON --papers PDF_ROOT --output PREPARED` 固定官方版本及显式题号。每题保留五篇原文；公开清单不含目标答案，逐题冻结目标身份屏蔽和发表前截止日期，官方种子字节另行绑定。

`edara-bench aiib-run-batch --batch PREPARED/batch.json --root NEW_RUN --config CONFIG.json --mode live --total-budget-microusd 35000000 --prior-consumed-microusd VERIFIED_PRIOR --overall-cap-microusd 100000000 --max-active 2` 顺序 bootstrap 后接入现有调度。凭据由启动者显式注入环境变量；入口不读取密钥文件。价格、模型角色和高思考参数在启动前核对，所有阶段与恢复共用每题 $7 原账本。原总预算余量不足时，启动前失败。

使用具名 tmux 会话；每五分钟保存状态快照，进展和错误追加 events.jsonl，status.json 与 HANDOFF.md 是派生视图。独占 launch.json 阻止重复协调器；不自动恢复中断的整批，不启动旧 run。常规科学修订及已有有界恢复保留，未恢复的工程阻塞、需要用户决定、资源或预算停止均封存本题。公共基础设施失效停止后续派发，未知结果不盲重发。

`edara-bench aiib-export --root NEW_RUN --output EXPORTS` 只读导出完整成果。outcomes 保存原生停止前证据，最终导出另读取在途请求结束后的账目，避免把停止控制当成退款或无费用。运行中不改源码、rubrics、Policy、proposer 或模型配置；所有改进仅在批次复盘中提出。


## 下一批共同配置：仅准备、未启动（2026-11-04）

[冻结清单](../evaluation/manifests/development-common-config-20261104-v1.json) 记录共用配置、模型角色、原生 profile 哈希、提示和 rubrics 绑定，以及尚未完成的逐题输入。完整 `runtime-common.json` 保存在本任务工作区制品中，包含本机 parser 路径，不进入 Git；它不含密钥。`mode="live"` 表示未来拟使用的运行方式，配置文件和阶段 `authorization_scope="research_plan"` 均不等于当前允许启动付费调用。

共用选择为 Policy v5、scope v2、rubrics v6、新 Plan 字段指导；若复用 IdeaBench 开发材料，继续使用现有入口及 `public-supplement/v2`、`concise-hypothesis/v1`，不由此确定正式主 benchmark。保留原 DeepSeek / GLM 高思考角色、阶段 Reviewer 1／1／3／1、来源限制和原有有界恢复。Proposal 的三个 Reviewer 槽分别为 DeepSeek、DeepSeek、GLM，不应描述为三种独立模型。

本次仅调用 `load_profile`、`freeze_runtime_config`、原生案例配置和提示/条目投影等纯校验函数；验证时禁止网络，不创建运行数据库、Runtime 或模型客户端。已发送请求仍用原提示重放。

未来启动前须先绑定固定案例与材料哈希、逐题来源边界和顺序，核对原累计费用及 unknown，并按当时可用渠道复核计价/容量与凭据是否可用。若这一步改变模型参数或其他共同配置，保存新冻结版本；旧价格快照不充当新的可用性证明。所有题从原始材料开始，同批不热改源码/提示/rubrics；普通科学失败保留，必要工程修改另建版本批次。当前没有新增预算 grant 或运行。

## 只读交付已有成果（X143）

当前只做离线收尾，不启动新的付费运行或恢复旧 run。工作台总览的“导出已有成果”对未完成研究同样可用；HTTP `GET /api/runs/{workspace_id}/research-delivery?format=html` 返回可独立阅读的页面，省略 format 返回 JSON。历史轮次沿用 `round_id` 查询参数。

```bash
edara-policy deliver --workspace WORKSPACE --output DELIVERY_DIR
edara-policy deliver --workspace WORKSPACE --run POLICY_RUN_ID --output DELIVERY_DIR
```

不传 `--run` 时读取活动轮次，传入时读取该 Policy run 绑定的轮次。全部读取使用 SQLite `mode=ro` 和 `query_only`，不初始化或迁移 schema。交付目录由调用方指定，应位于源码仓库外；文件名含内容哈希，同一快照可重复导出，已有不同内容不会覆盖。

Policy 正常返回（含失败、等待用户和预算停止）后，会在该 workspace 的 `deliveries/` 下保存同一交付，并在返回值附上 `delivery` 路径。若写出失败，返回值保留原 status/error 并另列 `delivery_error`；数据库中的已有内容不变，可稍后使用上述命令。强制杀进程、主机重启或抛出给上层的控制异常不保证自动生成文件。

报告分别列出运行状态、当前资格、原始评审及累计费用；历史问题不因导出而被标记解决。Topic 费用已包含执行费用，不能把两者相加。unknown 继续占款，不发起重试；新导出不是恢复授权。合格 Plan 与未审核草稿均保留其精确版本标识，正式 benchmark 导出规则保持不变。

## 当前收尾配置与恢复边界（2026-11-04）

第二轮与固定单步校准均已封存；当前只做离线收尾，旧恢复示例及历史预算不是恢复批次的授权。旧数据、原始请求、评审、失败和费用保持只读，不因新指导或源码通过测试而自动运行。

新候选配置为 `policy_guidance_version="goal-context/v5"`、`rubric_policy="stage-rubrics/v6"`；基准输入可显式采用 `benchmark_input_guidance_version="public-supplement/v2"`。这是尚未通过整体采用判定的候选配置清单，不是 benchmark 启动命令。原配置仍按原协议读取；既有请求优先复用冻结 system/user，不能用新提示解释成另一次已付费调用。

通用 `bootstrap(..., seed_document_titles={sha256: title})` 只接受实际输入文件的明确标题。恢复时省略参数会读取冻结标题，换标题构成输入变化；未传此项的旧启动不新增字段。标题只供选择阅读，不能作为来源准入或科学证据。评审祖先上下文仅在 v6 生效，需原生 adoption 与新绑定评审，不复用旧资格冒充新口径合格。

上线前需要无网络固定响应验证和独立的冻结行为校准。当前固定调用已经收尾但结论不足，不能因此自动启用候选。校准目标是每个固定请求只传输一次、结构解析失败不付费补写，但本次遗漏禁用网络恢复，GLM 一个请求发生两次未知传输并已停止。修正后的 `python -m tools.guidance_calibration ROOT MODEL --credentials PATH --repo REPO` 显式冻结禁用的 model_transport 策略，核验每请求至多一次传输。总时限到期先等待原生传输清理，保留部分回执及 unknown 占款；默认停止本模型的后续派发，不重发未知身份。校准还须禁用容量拒绝后的纠错子调用，并在发送前施加每固定请求一次的硬限额。若要继续其他尚未派发的独立判例，须另行冻结清单、验证所有 unknown 的原生本地传输关闭证据，并把旧占款及其他 worker 的剩余额度留在总上限内；原 unknown 身份仍不重发。ROOT 内的 manifest 与来源哈希必须先经离线核验；凭据路径必须显式指定，运行制品保持在仓库外。该单步约束不改变生产流程已授权的有界恢复。遇到“最终 Plan 前”与 `proposal_to_plan_design` 冲突，或计算结果没有真实输入/输出证据，保留原义务/失败并给出具体缺口；不改数据库状态制造成功。新批次必须冻结 worker 源码，运行时不得热改。 校准汇总读取 HTTP 错误时允许非 JSON 的网关页面，保存状态码与原始字节哈希；它不是模型回复，不能转换成科学失败、免费调用或新的重试。

定向测试使用 `python tools/test_runner.py run -- ...`，长检查用具名 tmux；日志与恢复脚本保存在仓库外 staging，脱敏结果进入现有能力索引。源码同步使用已配置 origin 的当前开发分支普通 fast-forward push；不包含用户本地 AGENTS 修改、真实运行记录或凭据。

批次收尾先关闭后续派发，再让已启动执行结束；暂停须经过原生控制并等待 worker 退出。仅无在途请求不足以证明可以切换源码：必须检查整个 Policy 步骤、未完成任务和占款。固定 worker 源码不热改；修复集中在同一源码版本离线验证，历史运行不因新代码通过而恢复或改写。最终导出源码与真实 worker 源码分别记录。

公开检索源冷却沿用原 Retry-After、查询额度和失败记录，不视为授权缺失。已结算的空白纠错回复只消耗原有名额；无有效回执的纠错停止调度并保留占款，明确的容量拒绝仍使用既有有界恢复。不得把反复读取同一失败回复当作运行进展。

用户允许替代研究问题时，保留原问题及其未回答状态，用新 RQ 标识登记当前范围。若同一 Topic 已完成实际发现检索，可在零预算人工契约命令中显式绑定 `topic_discovery_carryover` 协议和原范围答复；先核对原查询与不可变来源边界。X140 要求新契约重新处置查询、评价证据并独立 Review，不能沿用旧相关性结论或增加预算/查询额度。

新范围作者已保存，但树推进被旧 `blocked` Review 拦截时，核对其 owner 是否已 stop、原目标是否确实 `contract_superseded`、分支是否无未决调用及占款。X139 可只读忽略这一历史阻塞，不修改旧 job 或 Review。当前范围的坏输出必须走原有界恢复；程序调度遇到 unavailable/invalid_output 会等待恢复，避免无新增信息的循环。

若作者因依赖检查暂停，且请求已 prepared 却没有任何 attempt，不要删除请求或新建替代调用。使用原 `technical_recovery.preview/apply` 核验 `unclaimed_scientific_input` 回执；须先在副本验证完整原消费者，再在原执行显式 resume。回执绑定实际修复源码，原模型/请求/付费决定和累计费用保持；未知送达、已发送、材料变化或其他未决请求均不适用。

正式范围变更后若作者修订被 `runtime_inputs_changed` 拦在原旧草稿上，核对动作是否确实修订该 head、科学准入是否冻结了同一内容及失效原因。X137 仅允许这一旧稿作为修订输入；不能用它作为合格上游，也不能放宽其他失效依赖。验证后冻结含全部前序修复的新源码，通过原续跑入口继续；保留初次失败和费用，新版本重新独立评审。

人工范围变更后若同时出现 `topic_search_required` 与 `topic_search_query_limit`，先核对此前真实检索的契约与 mandate 链。X136 对同一 Topic、问题未改写且范围不扩大的正式变更，可只读承接原完整查询回执；不得直接增加查询额度、伪造检索完成或恢复旧科学通过。先在原库只读比较回执及累计次数，再冻结新源码，通过原答复/停止/后继入口继续；后续作者与 Review 必须绑定新契约。默认规则不承接改变 Topic 或问题内容的检索；同一 Topic 的明确问题变更只能使用上文 X140 的显式发现记录协议。

内部评审返回空白最终答案时，先核对原 raw、完成原因和结算状态。X135 仅允许完整已结算空输出通过原 schema recovery 补全；预览列出剩余共享槽和预算，续跑复用原评委及原材料。已有有效意见不重抽，reasoning 内容不能充当判词，未知送达先保留占款。用新冻结源码在副本验证原 Review 消费后，再通过既有 technical-recovery 恢复原任务；不热改活动 worker 或重置单题费用。

## KDD IdeaBench 开发批次（P333-X132）

开发诊断支持新配置同时指定 `policy_guidance_version="goal-context/v2"`、`rubric_policy="stage-rubrics/v3"` 和 `benchmark_input_guidance_version="public-supplement/v1"`（P333-X133）。先验证并冻结源码、配置与待运行样本，再启动新 cohort；不要热改现有 worker 或替换旧 attempt。新题的 rubric 采用使用绑定同一 round 的零调用本地命令。已有题须先停稳并核对未知费用，再通过原 review-policy 入口显式采用 v3、安排新独立评审；旧通过不自动继承。

用户同意缩小范围后，保存答复只是第一步。正式契约需记录当前范围与原未回答问题，受影响依赖重新评审；有条件的替代授权须先核验条件。不同指导版本、范围和续跑阶段分别记录与汇总，原每题累计预算不重置。校准后的真实模型效果仍待观察，不把离线边界测试当作指导收益。

已启动轮次的范围变更使用原 Workbench 契约版本命令，或绑定当前 round 的零预算 `research_contract` execution_scope 内调用 `register_contract(..., expected_version=OLD)` 与 `ensure_mandate(NEW)`。先暂停/停止并 drain 原 Policy；unknown 必须先核对。保留全部旧问题及原未回答范围，不将条件授权视为条件已经满足。指导变更的后继先正式停止原 root，再用 `route_continuation.preview_scientific(conn, execution_id, changes=..., response_ids=[...])` 查看预览，通过原 `RuntimeService.submit` 原样提交其中 command/config/剩余额度，保存回执后显式 resume。后继只复用原科学记录与累计账本，原 failure、outcome、raw 不改写；不得填造工程失败来换取续跑权限。

若字段纠错明明补齐 null，却提示替换有效科学判断，先查看原 operation 的输出恢复预览。`schema-null-retention-recovery/v1` 且 `model_calls_required=0` 表示原第一份付费补丁可免费消费；仍须在副本验证原 Review 消费后恢复，不能改原失败为成功。已绑定旧修复源码的后继不直接换代码运行；明确停止并保存当前状态后，通过原 technical-recovery 的后继入口冻结新源码和剩余额度。

候选问题的补证动作若因 `problem_unbound` 隔离，先核对所选当前轮问题是否属于同一候选，再按原 technical recovery 恢复付费决策；无需重新选择动作或变更 RQ。来源日期、屏蔽和准入边界继续生效。

Plan 作者遇到资源引用错误时，先区分登记 ID、未绑定能力需求与未来准备义务。目录为空不意味着必须取消研究设计；也不能将占位 ID 注册成已取得资源。新作者包将真实目录范围写入 schema，纠错仍使用原 R2 槽位并保留原草稿和费用。开发试跑若因此修复源码，须冻结新的源码批次并分别报告初次失败与修复后续跑；修复不只适用于尚未开始的案例。

若 Plan 修订报 `requirement_classification_unbound`，核对原包中的要求是否已经带有 `verification_stage`。新包只允许分类原本未分类的条目，已有阶段不重复回显；不能删除原义务或通过改阶段绕过 Gate。对历史资源或分类引用失败，先用原生 technical-recovery 预览核对科学绑定、owner、在途操作、剩余纠错槽和累计预算，再在获准的恢复阶段 apply/resume。已发送请求继续按原 schema 免费重放，字段诊断可使用尚未消耗的原纠错槽购买纠正草稿；原失败、响应及费用保留。不从 Topic 重启、不重置每题预算，也不能将恢复成功记成独立 Review 通过。

官方数据、eligibility、私有参考答案、模型配置和真实运行目录全部留在仓库外。先核对固定版本，再执行 `edara-bench ideabench-prepare --source SOURCE --eligibility ELIGIBILITY.json --output FROZEN`。`ideabench-candidates --source SOURCE --output CANDIDATES.json` 只输出筛选所需的公开参考文献和分组。准备操作原子发布且不覆盖已有不同输入。

使用 `edara-bench ideabench-run --case FROZEN/public/CASE.json --root RUNS --config GENERATION.json --mode live`。配置引用显式环境变量凭据，不读取隐式密钥文件；启动者负责注入获准复用的环境变量。模型与价格、思考参数、源码版本、指导版本和 rubrics 在调用前冻结。单题累计上限为 7 美元，bootstrap 和 Policy 共用 topic 账本；重新运行不能重新获得预算。默认 fake 是停止夹具，完整固定响应演练见 `tests/framework/test_ideabench.py`。

已有 attempt 必须显式 `--resume`，保持原参数、源码及原 R2 运行；终态直接返回原结果。unknown 走原结果核对，不能重发。需要修复时保存原失败与费用，另立注明源码版本的运行批次/原生恢复分支，不覆盖输入或把不同配置拼成一次成功。12 个固定题依次运行，前两题核对共同工程故障后再继续；长任务用具名 tmux，另存工作目录、日志和恢复命令。tmux 不负责容器重启恢复。

对已经 stop 的工程中断，不能直接 resume 或把旧状态改成 failed。使用 technical-recovery-preview 核对原失败、停止确认、当前科学绑定、无 owner／在途／unknown，以及原剩余预算；technical-recover 通过 route-continuation 创建新的 paused 后继，记录确切修复源码指纹，随后对后继 resume。继续使用原 Topic、round、模型和评审权限，保留已付费阶段成果。原作者失败之后若只追加了证据评估，原生恢复可接回原冻结草稿；修改、删除旧评估或改变来源、版本、授权时仍拒绝。恢复阶段与初次失败分别报告；不能重建 attempt 或替换原导出。

全部生成终止后运行 `edara-bench ideabench-export --case FROZEN/public/CASE.json --root RUNS --output EXPORTS`，将未完成题也冻结为缺失。导出只读研究库，不初始化或改写资格。默认 GPT-4o 缺少配置只阻断该评委的付费外评，不阻断已授权的生成。独立外评不能修改生成结果，也不能向未结束的 run 反馈分数。

`ideabench-freeze-evaluation --batch FROZEN --official-data SOURCE --exports EXPORTS --output EVALUATION` 绑定全部题目的确切导出，并对固定官方数据重新核验参考答案。导出携带原 attempt 与源码版本，不同源码 cohort 分开汇总；`ideabench-judge --bundle EVALUATION/bundle.json --official-source OFFICIAL_EVALUATORS --profile JUDGE.json --output JUDGE_RESULTS` 核验固定官方源码 blob 后原样发送三项评委提示。每题外评上限 1 美元，12 题至多 12 美元。默认接受显式配置的 GPT-4o 或其日期快照。用户明确选择替代评委时，添加 `--alternate-judge-model MODEL`，其值必须与 profile 的请求模型完全一致，并使用独立输出目录；此选择写入批次、请求及结果，不能将替代分数标为官方 GPT-4o 配置成绩。返回别名必须事先在 `text_response_model_aliases` 中声明。请求模型、返回模型、原文、日期、参数和费用全部保留。解析无效、截断或 unknown 不触发重新评分；unknown 保持占款。

新外评在创建批次/尝试记录前核对冻结能力、计价和显式凭据环境变量。凭据缺失时保留“未开始”，不生成无效分数；已完成的原结果重放无需再次提供凭据。渠道和模型的实际可用性仍需在已授权探针预算内核验，失败时不自动更换评委。

`ideabench-semantic --bundle EVALUATION/bundle.json --output METRICS --python EVAL_PYTHON` 通过独立 Python 环境运行官方 BERTScore/ROUGE/BLEU，不要求生成环境安装旧版 PyTorch。按官方依赖固定 `bert-score==0.3.13`、`transformers==4.43.1`、`evaluate==0.4.2`、`datasets==2.20.0`、`pyarrow==17.0.0`、`rouge_score==0.1.2`，CPU 可采用 `torch==2.3.1+cpu` 和 `numpy==1.26.4`；保存完整环境版本、模型 revision、BERTScore hash 和辅助指标模块 hash。缺少依赖或权重是待配置状态，不能记作零分。空白答案不初始化模型。

Idea-level 外部导入使用 `edara-bench ideabench-import-external --case CASE --input ADAPTER --output EXPORTS --arm evoscientist|ai-scientist-v2`。旧调用省略 `--arm` 时保持 EvoScientist 默认。外部 adapter 只能写一个 terminal candidate；查询、工具、过滤、模型、token、耗时和费用留在仓库外并以其 hash 绑定，缺失候选不得补生成。

三臂分析分别冻结三份 bundle，并对需要外部评审的两臂运行原 `ideabench-judge` 和 `ideabench-semantic`。`edara-bench ideabench-idea-report-v2` 生成逐对结果；外部臂的三个输入必须成组提供，但可只提供其中一个臂先生成正式子集报告，`arms_included` 与 `pairings` 不得暗示尚未完成的臂。涉及 E-DARA 的正式均值只存在于 exact source revision cohort，不得把不同源码版本合成单一系统均值。两套外部臂的 source commit、adapter、模型和 retrieval mode 同样不得混合。默认 judge 仍是 GPT-4o；显式 `GLM-5.3-flash` 只标记 provisional substitute。

`edara-bench ideabench-export-maturity --batch FROZEN --root RUNS --output EXPORTS --stage proposal|plan` 从现有 E-DARA 数据库只读导出成熟度敏感性。Proposal 使用最终 Proposal `idea` 与父 Idea `prediction` 的确定性拼接；Plan 使用最终 Plan `hypothesis`。导出后可分别 freeze、judge、semantic 并与同一外部 Idea candidates 生成独立 v2 报告。敏感性表只用于判断终态 Idea 是否被早期表述低估，不能替换主表、best-of 或进入 SOTA 声明。

定向补证在来源最终准入发布前即可进行分段提取。来源边界复用已完成下载的原 job、HTTP event、来源 ID 和原始文件 SHA256 核验可读性，不要求尚未发布的 `admitted_paper_id`；路径或标题相似不能代替该证明。日期与禁止身份仍复核，读取资格不授予科学通过。修复部署须更换冻结源码，保留原版失败，不热改在跑 worker。

独立 Review 的责任版本已经给出、但引用只指向其他上游版本时，`review-reference-completion/v1` 由原 Reviewer 只补缺少的字段引用。完整原包和捕获的逐项判断绑定到现有 R2 `output_correction` 槽位；普通纠错仍共用原两次。若两次结构纠错均有完整、无科学答案的上下文拒绝证明，且原付费评审能在本地按冻结契约解释，则允许唯一第三槽只补责任引用，并依照最近拒绝将子请求输出上限减半。此项替换无条件“两次耗尽即不能补引用”的旧限制，既有次数、拒绝 raw 和未知费用占用全部保留；第三槽失败或 unknown 不产生第四槽。原 Reviewer 身份和完整材料不变，返回值只能包含引用追加项，程序保留全部评分、理由、修改要求、责任版本、期限和既有引用。原 R1 消费者再次验证后才入库，技术回执不授予阶段通过，负面科学判断继续进入正常修订。

`output-review-field-alias/v1` 将原 ReviewPacket 唯一短引用的本地解释扩展到字段编号；只有原 packet 与冻结 alias catalog 精确一致、且短编号无歧义时，才在声明的引用字段映射到原字段路径。正文、判词和外来完整编号不改写。解释原响应不需要新模型调用，也不删除既有失败或费用。 新字段纠错使用 `output-correction/v10`；核验旧 v9 请求时仍使用其原证据编号投影，避免新解释能力改变旧失败回执的摘要与字段清单。

本地处理耗时先用 `tools/framework_profile_step.py --workspace <paused-copy> --execution-id <id> --step <completed-step> --output <new-directory> --profile` 定位，再以相同冻结库、同一候选源码并固定CPU亲和性，去掉 `--profile` 测量实际耗时。入口只读源库，在新目录复制后复用该步骤原付费结果、验证幂等消费和下一步准备；下一次模型调用前强制停止，socket及真实传输均禁止。输出包含阶段时间、SQL次数／取回量、缓存统计、cProfile及原记录／预算／冻结配置校验。离线回放延长的owner租约仅用于测量，不能作为真实心跳和暂停及时性的证明。

比较完整观察、审核包、科学资格和原始回执，分别报告性能改进与科学合格。冷读、缓存命中、无关历史增长以及材料变化、暂停、取消通过定向离线测试核验；模型调用数、费用和恢复计数不因性能整改重置。索引由既有Runtime初始化增量建立，不重建或覆盖研究库。此测量工具不会恢复真实run；暂停状态必须由后续明确启动操作解除。

真实worker仍运行时，性能修改留在独立源码副本；不得原地修改其源码身份、配置或重启进程。使用已有冻结库重放完整步骤，补充当前库的一致性只读副本验证最新阶段；离线任务固定单核并降低CPU/I/O优先级，禁止网络和真实模型调用。旧慢步骤的离线延长租约不进入真实配置。运行中数据库的增量backup可能因持续提交而反复重启，应使用有界的一致性读取快照完成复制，并尽快结束事务；不把读取事务跨越模型调用或整轮测试。保留未完成复制及原因，只有backup成功的副本可参与结果比较。验收后的补丁与当前部署分别报告，不把隔离源码通过当成在线优化已生效。 run完成后整合补丁，以当前提交为新基准冻结两份源码，重新比较历史付费步骤与完成态的审核包、资格和观察；完整步骤计时与profiler分开执行。真实库保持只读，比较前后数据库文件及费用摘要；集成源码不改变已结束run的冻结配置，也不启动新的实验或模型调用。

模型输出只有开头 Markdown 代码围栏时，若 HTTP 响应完整结束且其后全部内容是一个严格、完整的 JSON 对象，复用现有本地包装解释并保存 `json-open-fenced-object/v1` 证明。保留原字节、错误、费用和前置说明，不补造 JSON 值；多个对象、尾随判断、重复字段、非法数值或 provider 截断仍阻断。机器字段回显与后续 schema 缺陷继续由原契约处理。

原补证任务在筛选、读取或提取之间暂停后，普通 resume 继续原查询和付费结果。候选尚未审核时，自己的查询进度改变 `search_obligations` 不再使任务过期；仍核对原目标、查询、引用内容、候选版本、必要要求与研究路径。新增独立审核或科学资格变化需要重新观察，不能借续跑跳过。

候选审核查询按 `candidate-evidence/v2` 无损去重：所有结果仍在逐平台记录中，顶层没有 `works` 不代表没有结果。已有 v1 审核请求继续原样回放；检查投影时可按逐平台顺序展开结果并重建引用目录，与原完整材料逐字段核对。此变化不释放费用、重置次数或改变科学 Gate。

启用 `research-design/v3` 或 `stage-rubrics/v9`（`ideabench_run`/`aiib` 默认启用 `stage-rubrics/v9`，显式 `v1..v8` 仍保持原样）时，包级投影切换为 `candidate-evidence/v3`（`source_library` + `source_ref`、去 `transport_receipts`、280 字摘要压缩）；Policy `atom_research_memory` 对已关闭 need 只保留 `read_count`/`card_refs`/`omitted`，`selection_packet` 过滤已关闭 `atom_history` inspect offer，避免重演过时上下文。

原始纯模型请求的无答案容量拒绝也进入现有输出恢复入口。预览以 `capacity_recovery` 显示剩余原槽位、下一输出上限、预计费用和原未知费用占用；普通 resume 会继续原消费者和审核步骤。历史请求、原配置与审核结论不改写，不裁剪冻结材料。该恢复只适用于完整上下文拒绝，不适用于认证错误、不明确的发送状态、已返回科学答案或外部写操作。

后续新调用复用同 profile 的已验证容量恢复上限，避免每次从已遭拒绝的最大输出分配重新开始。查看原 prepared request 的 `capacity_decision.budget_snapshot.observed_output_bound` 可定位依据；上限与来源回执同时核验，不能由调用者任意填写。旧调用恢复仍使用旧报价，不因发现更小上限重新生成；已有未知费用继续占用 Topic 预算，科学否定仍进入研究修订。

搜索及来源状态复用 R2 未决调用判定：已验证并保留费用的容量拒绝不令已完成检索永久显示 `atom_search_unknown`。真实未决调用、未完成原消费者和科学否定分别保留各自恢复或修订路径。

多 Reviewer 审核的恢复次数按每个已冻结 Reviewer 槽位核对。阶段任务的历史失败计数仍保留，不能把兄弟 Reviewer 已用的纠错当作该 Reviewer 已用次数；具体剩余次数以原 operation 的输出恢复预览为准，普通纠错每个原输出最多两次，包含容量纠错；本页责任引用补全规定的容量拒绝例外仅多一个引用槽。先用技术恢复 preview/apply 接回原消费者，再正常 resume；已完成 Reviewer 不重审，旧 raw、失败和费用不变。部分审核使 `eligibility` 改变时，原任务故障仍然有效，不因此新建同一审核机会。

`output-correction/v9` 在列出坏字段前保留既有本地表示映射，原值、映射依据和同一未完成记录的有限上下文随纠错请求绑定；有效 Reviewer 判词、理由和要求不发送给纠错模型且不可修改。旧 v8 两次均失败时，只有逐项验证旧请求、raw、失败槽和部分修复，并证明确定性投影严格减少待修字段，才允许追加第 3、4 槽。预览显示 `legacy_projection_continuation` 和 `attempt_limit`；这是一次上限为 4 的协议修复，旧次数与费用不清零，新 v9 普通调用仍最多两次。预算、控制、unknown 和原科学消费者校验继续生效，字段修复不授予科学接受。故障隔离的原任务通过既有技术恢复 preview/apply 和 resume 接回，不新建审核意见。

字段纠错收到完整的上下文拒绝时，占用原纠错次数并保留全额未知费用；系统只在剩余原槽位降低输出上限，不重发旧拒绝请求。预览显示 `reduce_child_output_capacity`、拒绝 operation、下一输出上限和保留费用。普通两次耗尽后仅本页已证明容量拒绝的责任引用补全可使用唯一第三槽；余额不足、控制暂停或取消仍阻止新发送。完整原 Reviewer 结果继续复用；字段修复不改变有效判词、理由和要求，正式 R1 消费后仍可能进入科研修订。

暂停步骤恢复时，程序路由继续核验原请求及原执行轮次，不能把系统附加轮次后的回执结果误作原请求。恢复同一冻结路由不购买新的 Selection 或重做独立审核；状态或材料变更仍按既有重观察规则处理。

对已记录 `pending/unavailable` 的审核，恢复继续原步骤与准入，复用原 Reviewer 响应和剩余字段纠错次数。完成后保留旧技术失败 outcome，追加 `review-consumption-completion` 回执；当前科学资格以原 bundle 的独立判断为准。该入口不重置预算、纠错次数或审核机会，否定判断仍转入科研修订。

审核响应引用了原 packet 的正文／RQ／约束字段时，先走既有输出 preview 检查本地引用类型解释。历史 schema 必须与原 packet 精确匹配；来源检查编号的单字符遗漏还须由项内完整来源引用和原清单唯一证明。预检 `ready` 只说明原响应可消费，不代表科学通过；`partial`、`insufficient` 和 `misaligned` 保持原样。即使两次额外模型回合已耗尽，已付费结果的本地解释仍不新增调用或重置额度。先在副本贯通原容量子调用、审核回执及 Policy 发布，再恢复原 execution。

数据库锁竞争先检查写事务内的工作量，不盲目重发整批或扩大超时。路径版本保护只读当前 cursor；子任务领取与绑定原子提交，绑定失败整体回滚。异常保留到既有 failure 记录，预览／应用继续复用原 action 和成功兄弟成员，不重买原 Policy 选择。已完成的 `done` 和 `partial` 子任务保持原记录；部分成功搜索的有效平台结果仍可消费。

若停止发生在作者子任务尚未登记时，还应测量 `bind_job` 内父版本审核绑定，而非仅检查模型响应后的发布。绑定与发送前依赖校验共用已有的阶段内读取复用；发送及实验启动在校验结束后再次核对租约。隔离副本用原决定贯通子任务登记、科研准入、报价和下一次模型调用边界，并核对绑定、费用与原科研记录不变；使用原租约时长验证，禁止真实传输。按原 execution 的控制版本恢复，保留旧失败，不重新购买已保存的 Policy 决定。

若 `heartbeat_diagnostics` 出现 busy 重试及租约过期，核对是否已存在原 `research_commands` 的版本发布回执。科研家族／问题索引的全量读取已移到写锁外；结果记录也不在外层写事务中嵌套这次扫描。未被新 owner 或控制替换的过期 worker 收尾为 `waiting/runtime_lease_lost`。先在数据库副本禁止新模型调用，验证同一步消费已提交版本、费用和历史逐项保留，再按原 control revision 恢复；不重新生成已发布作者结果，也不延长租约来掩盖锁占用。既有独立审核及 Gate 仍决定科学晋升。

单项与批次共同读取每个 need 的 `query_contract`：旧轮次尚未完成、次数／读取额度耗尽或无进展的 need 不再进入新批次选择。历史已冻结选择仍由原消费者记录真实停止原因并重新规划，不能伪造完成或重置额度。原搜索、筛选、失败和费用保留，普通来源获取失败不转成要求用户补论文。

## X131：主链转换与有界恢复

新建研究轮次默认在现有 start 预览和回执冻结 v2；旧轮次不会静默改变。旧轮次采用阶段子集时，先暂停并 drain 原运行，核对 worker、预算、unknown 和未完成 Review。使用现有 `edara-policy review-policy-preview --workspace WORKSPACE --policy-version research-stage/light-plan-v1 --rubric-policy stage-rubrics/v2`，或 `ResearchService.review_policy_preview(active_policy, rubric_policy='stage-rubrics/v2')`；保存预览，再通过 `review-policy-apply --workspace WORKSPACE --preview-file PREVIEW --idempotency-key KEY` 或同一 service 的人工入口采用。预览和采用本身零模型调用、零新增费用；后续科学重评走原预算。

检查回执中的规范摘要、上一 rubric、当前 head 绑定、retained_reviews 和 requires_new_bound_reviews。v2 可以保留已终结而结构未完成的旧契约评审，不先付费补齐旧全 14 项；它不会把旧无效输出变成有效意见，失败与费用不删除。未决传输、未承接负债或未终结 attempt 必须先沿原恢复入口处理。相同 key 返回原回执，新 key 重复采用及降级被拒绝。不要修改历史规范、raw、Review、round 或冻结配置。

采用后按依赖顺序重新评审，核对真实 Author/Reviewer 包和输出 schema 分别只有 Idea 5、Method 8、Proposal 4、Plan 8 个 rubric，并保留 constraints、必需 RQ、来源和到期义务检查。每项均为当前职责，不能通过 future/N/A 规避。Result 为 7 项，Synthesis 为 6 项；Preparation 仍查确切 Plan 的工程回执。旧合格状态不等于新绑定通过；上游修订会使后续绑定失效。运行到合格 Plan 不代表实验已经执行或获得实证结论。

新 Topic 默认候选驱动 `idea-first-evidence/v3`，范围协议为 `edara.research-scope/candidate-v1`。已有 execution 不自动升级。使用现有命令 `edara-policy technical-recovery-preview --workspace WORKSPACE --execution-id ID --evidence-search-policy idea-first-evidence/v3` 读取规则变化、原响应复用、剩余纠错次数、待处理任务和预算。HTTP 同入口接受 `policy=idea-first-evidence/v3`，apply 请求也显式绑定此值、preview ID 和控制 revision。

apply 只创建同轮后继、追加授权和不可变回执，并保持暂停；需要后续明确 resume 才会执行任何消费者。预检要求原 Policy 已暂停且 drain 完成、没有有效 worker 租约和其他派发授权、无未承接的未知负债，且本轮尚未发布科研候选。转换保留 Topic 总额度、历史失败及 unknown 占用。恢复原付费来源响应只运行原 schema／消费者和本地来源核验，无法本地处理的响应保留原恢复入口；不自动继续未开始的全局探索。

v3 的合法推进路径围绕候选实际依赖：单篇下载失败记录为来源限制并换来源或放弃；查询部分成功逐平台保留，不能写成全部失败。格式错误做有界字段纠错，独立审核缺项只补缺项；有效否定做研究修订。错误码不是获得恢复入口的白名单。未知工程错误在副作用已记录后隔离任务；没有合法独立工作时显示等待工程修复。只有预算、授权、配置或状态完整性问题要求明确暂停，普通论文不可获取不要求用户补论文。

阶段独立审核已通过后应推进下一阶段。若 Policy 再次选择修订同一合格稿，先核对是否有 Review 之后的真实新依据；已接受的限制或旧研究理由不能单独触发重做。新观察的 `qualified-research-reopen/v1` 使用原 `plan_reopen_candidates` 目录和科学准入账本，提供精确来源绑定的 reopen；作者获得原保存的新依据，修订后仍须独立审核。下游独立否定只对当前同轮祖先链开放，未审核文字不算新发现。部署修复后，对尚未发送的过期选择先在副本禁止新调用，验证原选择／审核／费用留存并进入重新规划，再通过原控制 revision 恢复同一 run。停止边界保持 `plan_reviewed`。

若新的科研制品已发布，但路径推进被旧 `stale` 步骤的 blocked 子任务挡住，先核对原响应、结算及零在途。统一步骤入口会用原 R2 supersession 回执关闭过期任务树；若根执行已 failed，`technical-recovery-preview` 提供 `recovery_kind=stale_work`，核验最后一步已完成、原任务树／执行归属、配置摘要、控制和预算。按 preview/revision 应用后根执行保持 paused，最后的 done 步骤及原失败子任务不改写；resume 才在原 worker 收尾历史任务并推进下游独立 Review。原失败快照、原响应和所有费用保留，不重写科学结论或重新购买已完成作者结果。

若作者已返回 `needs_policy / evidence_needed` 等交接而 Policy 继续要求同一稿补写缺失材料，检查实际冻结 Policy 请求中的 `author_handoffs`，不能只检查数据库原结果。新观察通过 `author-policy-handoff/v1` 保留当前版本交接的完整原因、基础版本和原步骤；历史窗口缩短不会抹去尚属当前版本的交接。先结算在途并使用既有 pause/resume 入口部署观察修复，原付费选择和作者结果继续按原身份处理。新 Policy 应先处理交接所指输入或科学选择，不能把格式重试当成新材料，也不能改写独立否定来达到终点。

如果完整交接已经送达而 Policy 仍改写同一作者任务，核对原 author-packet 回执中的实际输入。`author-material-wait/v1` 对已验证的 `evidence_needed` 禁止以新措辞重复购买相同材料上的作者工作，记录 `revision_no_progress` 并通过原重规划入口继续；新菜单显示 `author_material_required`。补充真实输入或按新 Review 依据调整上游设计后重新评估，不能重置旧失败、费用或未解决的科学要求。旧付费选择保留，尚未发送的重复作者动作可记录为未执行；已经发送或 unknown 的操作不受新工作拦截替代。

新的资源请求在选择阶段按状态校验 requirements；若 needs_resources 给出自由文本对象，原有 Policy task 纠错可改为合法 ResourceNeed，再由原消费者绑定等待 job。两次纠错额度、预算和授权检查不变。历史已派发的无类型资源请求保留原失败，不自动重买问题或伪造资源；开发批次的后续新案例才使用修复后的冻结源码。

若已付费的 `request_user_input` 因研究决策上下文被误按资源需求校验而隔离，修复消费者后通过既有技术恢复 preview/apply 重入原任务，保留原 question、options、requirements、失败和费用，不重新购买问题。`needs_user_decision` 的上下文保持原文；`needs_resources` 仍要求有效 ResourceNeed 和原等待任务，不能用决策上下文申请资源或扩大权限。 新的 Policy 输入使用 `research-user-response/v1` 保留已保存人类答复原文及其请求绑定；旧冻结请求仍按原投影核验，不重写历史。回答本身不授予预算，权限变化只能来自现有 respond 入口显式保存的 mandate_changes。

广义研究树授权中的 Proposal→Plan 绑定是阶段交接，不缩减已授权的上游设计范围。新的 `research-tree-upstream-reopen/v1` 输入只允许在当前活动路径上，凭既有 qualified reopening 入口核验的新证据、独立下游 Review 或明确人类变更，重开合格 Idea/Method/Proposal。仍限原 allowed_artifact_kinds；普通 revise/fork、无新依据、非活动路径和窄 Plan-only 授权继续受阻。新上游版本必须重新独立评审，旧 Plan 因依赖失效而不能交付；正常阶段交接负责绑定新 Proposal，不改写旧授权、评审、费用或冻结菜单。

Plan Review 的新路由协议不会授权任何新动作。Policy 先处理 `user_scope`，再自动回溯最近 `upstream_change`，然后才允许 Plan 局部修复和补证。只要仍有 `plan_local` 或 `evidence_search`，不得启动 `external_limits_exhausted`。只有所有 blocking finding 均被精确路由为外部限制、依赖闭包完整且搜索完成后，系统才发起一次 `external-limit-confirmation/v1` 作者任务；作者若产生新 Plan 必须重新审核，只有返回原 Plan 和 `evidence_needed` 才进入 `plan_delivered`。历史 packet 没有该协议时继续使用旧格式重放，不补写或重评。

若上游修订后的当前阻塞意见存在于保存的观察，却未进入实际 Policy 请求，检查 `current_task` 是否仍指向资格为 `stale` 的旧 Plan。广义研究树的新观察不再应用该 Plan 的单阶段过滤，保留当前上游反馈和可选问题引用；原请求、评审、失败和费用均保留。通过既有暂停/恢复边界继续原运行，冻结步骤依旧消费其原观察，后续新步骤使用新观察；不得修改旧输入以伪装反馈已经送达。

验收上游修订时，核对最早受影响节点是否形成新版本、该版本是否独立评审，以及绑定旧版本的 Proposal/Plan 是否保持 `stale`，直至各自更新依赖并重新评审。未受影响祖先不应被强制重写。Method 的历史 `eligible` 可能同时带有非阻塞意见，不等于材料可得性或所有测量细节都已通过；新的评审必须明确区分定义缺失与资源未取得，冻结的旧 Review 继续保留原指令和原判决。

若未送审草稿因来源依赖无法绑定，或检索额度／轮次耗尽而受阻，`candidate-source-revision/v2` 在原 author offer 展示完整依赖诊断、受限查询、已完成检索的可用依据和下一步独立审核。旧 v1 请求保留原规则；新版本只开放草稿修订，不替作者建立关系、补写来源或授予科学资格。Policy 可修订候选，使其实际依赖落在可完成的证据范围内；不能隐藏必要 RQ、反证或保留 gap／上游仍依赖的来源。已有或 unknown Review 必须先沿原恢复路径处理。该入口不重置查询、恢复次数或费用；旧暂停的停止决策在新观察下过期后保留并重新规划。续跑前核对暂停／drain、原付费响应和费用、额度及新菜单，副本重放禁止外网和新模型调用。

初次 X131 验收仅包含离线验证与真实库只读转换预览。用户后续已授权转换、启动和五分钟监测；实际运行状态以运行记录及交接为准，终点仍是独立 `plan_reviewed`，没有实验执行授权。后文 v2 的全核心前置、首轮四查询和自动核心修订均为历史策略操作说明。

Core 修订必须处理请求中冻结的 `required_noncore_ids`；保留这些必需核心只增加其他项仍是 `revision_no_progress`，沿原拒绝回执占用提案次数。新清单仍须独立 Review，移出或降级不能写成科学否定。旧请求不追溯增加此约束。两次提案耗尽后不能靠新 execution 重置同一研究轮；如用户授权新研究轮，沿 `research_rounds.preview/start` 明确关联前驱，保留原 Topic 预算和全部历史负债。

候选激活或科学回溯可越过已核验的任务隔离，不要求把原失败状态改成成功。检查包含原分支的在途任务、attempt/call 占用和最新完整性诊断；无隔离回执、未知结果或新完整性故障仍须恢复原任务。科学回溯仍另需原独立否决或已核验科学依据。

同一研究问题的多条覆盖缺口可以通过原消费者发布，所有理由原样保留。历史因此隔离的任务沿原 technical recovery preview/apply 复用付费响应；先在数据库副本核对发布和历史费用，再接续原 run，不手工合并、删除缺口或修改原响应。

## X130：主链恢复和原结果复用

历史输出同时存在 JSON 语法和字段缺陷时，只读预检可显示完整恢复路径；普通 resume 先保存本地语法证明，再在原两次额外模型回合内修正剩余字段。`model-json-schema-field-header/v1` 仅恢复单个 schema 已声明字段的损坏头，保留完整原值和损坏头附注；歧义、截断、无法确认所属字段或需要丢弃其他值时拒绝。科学结论、有效判断、旧失败、原 raw 和费用不改写。恢复结果必须由原消费者发布，不能把预检可恢复或字段校验通过当作科学审核通过。

来源审核已有有效否决、但被完整覆盖校验隔离时，沿同一 preview/apply 和原消费者恢复；发布的是原 `needs_revision`，下一步为来源清单修订。接受结论仍须覆盖全部已选来源与四项准则，未知引用和总体判词矛盾不能凭否决豁免。无需重买同一审核或为未执行的通过检查增加补审。

技术预览会优先列出同材料下尚未恢复的批次成员。apply 保存原失败、批次与控制版本，保持旧 Policy outcome；resume 先执行原批次恢复，再重新观察。它不补发已成功成员，也不重置纠错次数；若材料、配置或副作用状态无法核验则拒绝。暂停／重启可继续未完成的恢复命令。审核准备失败使用相同任务隔离入口，不能跳过独立审核。

唯一完整 JSON 块外的模型说明保存在处理回执的 `unconsumed_text`，便于检查适用限制；该解释不增加科学证据或修改判词。原请求、原 raw 和首次失败处理仍可查。Topic 检索额度耗尽后关闭新搜索菜单；已有搜索按原 job 复用已占用查询，不再次扣额度。

若原来源已下载并解析，提取中断后从同一 source job 的成功 HTTP 回执、event 和内容哈希定位原文档，继续原 section／atomize job，无需再次下载。回执缺失、URL／execution 不符或多份不同字节不能自动绑定。

先用现有输出 recovery preview 或技术恢复 preview 查看实际失败类别、剩余次数、原预算占用及下一步。完整成功响应只解释和消费一次；已有响应不重新购买。额外字段先作为 `unconsumed_fields` 留在回执，缺字段或类型／引用错误进入最多两轮的原调用字段纠错。纠错和故障后的再次规划共享上限。冻结机器字段由系统绑定，不能从模型文字获得授权。

旧菜单校验通过但派发前才发现额度冲突时，技术预检必须证明该动作尚未预留查询或执行外部操作、原付费选择及材料仍匹配。应用追加失败快照和控制版本回执，将原 execution 暂停；resume 在原选择的剩余纠错槽位内重新校验，旧 action job、选择和费用保留。此前一次纠错已成功的情况仅剩最后一次；旧成功回执不会被改成失败。查询上限按每核和阶段剩余值计算，首轮至少 4 次、累计最多 8 次、最多 2 轮；并发派发在写事务中预留。

状态区分等待传输重试、输出纠错、改走其他路径、修订核心、等待工程修复、等待对账和预算不足。模型传输仍最多四次尝试，退避基准 10／30／90 秒。独立有效否定沿研究修订处理，不以重新抽取整份报告解决。来源替代路径耗尽显示 `source_alternatives_exhausted`，不要求用户提供普通论文。

Idea 之前，核心路径耗尽可提出替代／精简清单。每个原研究轮最多两轮提案，所有提案都必须经过独立 CoreReview；原已接受 Review 不重审。接受前保持原活动清单，接受后用激活和兼容评估复用回执切换；不得隐藏未覆盖研究问题或把无法获取当作科学否定。原预算、未知费用占用、查询额度和失败记录始终累计。

历史库的 R2 正常初始化会幂等补充 `jobs(parent_job_id)` 索引；仅改变查询访问路径，不更新任务或费用。只读诊断仍不会初始化或迁移数据库。材料窗口保留引用时使用稳定排序，新目录不再受进程散列随机化影响；原冻结目录和原请求仍按原记录恢复。

`mainline-task/v2` 将普通问题证据评估延后到必需 Core Gate 就绪之后。该动作不能代替独立 Core Exploration；菜单、校验和派发共用同一前置约束，Core 探索、检索和可用修订仍可继续。约束版本进入观察令牌，旧的未执行选择沿已有 stale/reobserve 路径重新规划；已有付费评估按原冻结材料继续消费。历史 v1 菜单、原响应和费用保留，新版本仍使用相同的实际剩余查询额度。

旧记录若首轮查询不足首次评估所需的最低数量，共享查询约束允许在原剩余额度和轮次内补足差额，再进入首次独立评估。补足不能重置轮次或查询，也不能绕过阶段上限；没有足够剩余额度时仍走原耗尽／修订路径。新首轮继续要求至少四条查询。

耗尽后的核心修订核验最近独立评估所绑定的完整搜索轮次回执，不假定每次搜索对应一次评估。尚可评估的新材料先评估；已覆盖全部搜索但仍为 `needs_more`，或最低查询数无法在原额度内达到时，可沿既有独立审核修订核心，不能把这些情况写成科学否定。

## X129：原 Core Exploration 输出恢复

先暂停并只读核对原评估 request/raw、失败 processing、目标材料和费用。`needs_more` 即使覆盖明细漏填引用也可以原样发布为未完成评估，界面与作者上下文保留 `coverage_diagnostics`；它不能视为 sufficient/gap。覆盖中引用的原论文必须属于该目标且确实在原审核包中，不能引用其他 core 或把原论文当作独立证据。

访问受限的 gap 必须有原始完整候选处置、对应 target/need 的 `atom-source-unavailable/v1` 及可核验访问回执，并保留 gap 与 limitations。处理器明确显示不可访问来源，不向用户索要论文，不把失败转换成科学事实。尚未处理的相关候选、无回执的失败、unknown 和必要未完成工作仍阻断。新的输出 schema 提供引用目录和上述规则；旧请求、判词和费用不改写。

普通 resume 优先消费已付输出，精确包未变时允许跨过无关全局观察变化；同一输出只发布一次。原始技术错误仍可查，正式科学记录与原回执重验后才解除其对后续 Gate 的阻挡。已保留 needs_more 的后续评估必须先有新科研材料，不重新抽取旧意见。

## X128：冻结任务校验后的有界纠错

`search_scope` 必须继续原 need 的冻结范围。此前批次编译器只报普通错误，已有 `policy_task` 纠错授权无法据此启动；现在返回字段路径和原值，复用最多两次的原 R2 correction slots。相同诊断也覆盖批次目标/需求、查询数量/结果上限、空查询，以及结论任务误填的身份字段。纠错不能换 Offer 或改程序绑定；次数用尽、预算不足、控制中断和真正科学否决仍各走原流程。

历史 run 若为 `waiting / output_blocked`，先只读核验原 job、request、预算、控制版本与纠错余量，离线复现后使用普通 resume。消费者复用原付费响应，只为必要的纠错 child 单独记账；旧失败 processing 不覆盖，已接受 Core Review 和补审不再调用。完成后继续原 Policy step、dispatcher 和独立科学 Gate。未经旧契约授权的响应不因本修复自动获得重试权限。

输出的可选引用集合若在原冻结 schema 中没有任何合法成员（`items: false` 或空枚举），只有 `[]` 是合法表示。既有本地输出解释保存原成员到 `unconsumed_collection_members`，消费者取得空集合；原响应和两个失败纠错槽位均不覆盖、不重置。若其他字段也有缺陷，沿用字段纠错并明确要求修复整个集合，不能要求填入一个不可能合法的 ID。必需证据、非空可选项或有前缀成员的集合不适用；完整 schema 和科学消费者仍须分别通过。

CoreSet 独立审核通过后的旧评估复用，比较目标、来源、探索记录、研究问题、成员角色与限制条件；单独的入选理由措辞变化不改变目标证据。新理由由新 Core Review 审核，原评估经显式复用回执沿用，原消费者继续读取原 CoreSet。变更科学限制仍不能复用，且不重置已消费的研究额度。

## X127：原子补证的来源失败与原批次恢复

公开 PDF 的地址身份规范化与服务端重定向分开处理：arXiv 身份统一到无后缀 PDF 路径，实际重定向明确给出的 PDF 地址保留，不能由客户端反复改回前一地址。逐跳公开地址校验、无凭据传递、五次重定向和 60 秒总时限不变。旧 HTTP 回执若证明同一请求地址被反复重写、而当前转换可到达不同的服务端目标，作为新的技术输入进入现有 `public-source-wait/v1` 重试；仍累计每来源最多三次，不改旧回执或费用。新的失败继续按实际来源状态处置，不能反复借用旧修复理由。

Core Review 之后的 `atom_evidence` / `atom_evidence_batch` 现在直接复用来源读取账和公开下载回执：单篇 HTML/残缺 PDF、拒绝访问、HTTP 错误、连接/读取失败或 Retry-After 延后，记为 `atom-source-unavailable/v1`，继续本次已筛选候选。全部候选不可读时仍完成这次查询处置，把获取限制交给独立 Core Exploration 决定后续检索或科学缺口；失败本身不证明论文已读、没有证据或科学否决，也不要求用户补论文。查询、候选、读取和评估上限仍按原冻结配置累计。

来源处置必须匹配原 download job、原 HTTP event、URL、研究轮次和具体 evidence target；没有模型操作或子任务的下载失败才可使用此路径。研究树只有核实所属 read/round 已完成，才解除该下载对后续 Gate 的阻挡。原下载保持 blocked，原事件、错误、已付费筛选和独立关系审核均保留。parser 配置、模型服务、预算、暂停和未授权 unknown 不会被当作单篇获取失败吞掉。DOI 重定向至 arXiv 摘要页时，每一跳复用原 PDF URL 规范化及公开网络校验。

历史单成员 `resource_waiting` 沿原 resume 继续。旧并行批次已使根执行 failed 时，复用下面的 `technical-recovery-preview` / `technical-recover`，新增窄范围 `recovery_kind=atom_source_acquisition`。预检必须核验原已结算 Policy 选择、每个成员的 frozen target/query、已完成兄弟任务、明确的下载失败、科学绑定和费用责任；已有不相关失败、未授权 unknown 或在途操作仍阻断。应用把完整原失败快照追加到不可变命令回执，保留 execution/run/action 身份、冻结配置和费用；完成成员不改写，原失败成员恢复为可复用状态，随后走普通 resume。恢复入口的只读科学预检在同一不间断事务中复用现有读取缓存，写入前结束缓存作用域；控制和预算始终实时核验。

完整单成员、三成员并行、旧失败批次恢复及真实库副本的零发送重放见 [X127 验证记录](../evaluation/manifests/atom-source-recovery-20261030.json)。X123 继续处理 CoreSet 冻结前的核心来源重选，两条路径共享原 Admission、来源回执和科学 Gate。

## X125–X126：模型服务恢复与自动补审

新执行冻结 `recovery_policy.model_transport`（`model-transport-recovery/v1`）和 `core_review_completion`。纯模型调用最多 4 次 attempt，连接失败、临时 HTTP 和已关闭传输的读取/写入超时共用上限；默认等待 10/30/90 秒，±20% 抖动，合法 Retry-After 作为最短等待。HTTP 覆盖 408/409/429/500/502/503/504/529；明确认证、额度、参数、上下文错误不重发。等待持久化、释放容量、检查控制，execution 原心跳继续；provider transport 不另设重试。

结果不明只在原请求指纹、已关闭本地传输和明确网络异常均可核验时进入上述范围。远端可能已经生成并计费，旧 hold 全额保留，每次新 attempt 再检查 Topic/run/action 预算。取消、失主且无关闭证明、外部 Effect/远程任务不继承此权限。首个完整 HTTP 成功响应锁定为唯一消费响应，后来的响应继续留存并核算；JSON/schema/科学问题不触发传输重采样。原 response 表按 operation/attempt 唯一，迁移保留旧 ID、内容、hash、处理和结算，并保留不可变触发器。

新 Policy 在正常 Core Review 消费失败后，或购买下一条新 Policy 决策前，自动处理原轮次当前 CoreDraft 的缺项。`output-correction/v7` 复用原 correction slots，最多两轮，仅补漏项与引用不匹配项；第二轮只接收仍未完成的检查。原请求、原 Reviewer profile、系统构造的 ReviewPacket、原 findings 及每轮有效判断保留，旧 Reviewer 意见文字不发给补审模型。接受仍要求完整来源、单位/适用条件、候选与整体覆盖；有效独立负评足以要求修订，不必先补齐正面覆盖，更不能重审到通过。定性结论检查适用边界，不编造数值单位。v6 手动补审的旧授权仍保留原一轮额度。

历史 execution 不原地改冻结 config。先运行 `edara-policy model-recovery-preview --workspace <topic-workspace> --execution-id <execution-id>`；预检是只读、零模型调用，给出精确旧 operation、已用/剩余次数、8 类临时 HTTP 范围、缺项、单次费用上界和原预算。确认预检后用 `model-recover`，另传 `--expected-preview-id`、`--expected-control-revision`、`--idempotency-key`、`--reason`。它追加 `execution-model-recovery/v1` 命令回执并保持暂停；随后使用原 resume。恢复次数按原 operation 累计，重复 apply/resume 不刷新次数或释放资金。额度耗尽后不能通过再次采用同一策略重新开始。

Workbench 执行详情提供“模型故障与补审恢复预检”；GET `/executions/{id}/model-recovery-preview` 与 POST `/executions/{id}/model-recovery` 位于原 `/api/runs/{run_id}` 下，POST 使用原控制版本、预检摘要与幂等键。调用详情展示全部 responses、selected_raw_id、等待时间、剩余尝试和费用。临时服务故障、补审失败、科学修订和预算不足分别解释，不要求用户提供论文。安装补丁和只读预检均不启动研究。 补审缺失整个 rubric 维度时，检查清单会包含逐核心/候选检查或整体组合检查；两轮后仍缺项时，执行详情列出对象、维度和允许引用。首页只读取当前传输小投影，完整审核材料按需读取。

复用检查：已查看归档 `storage/model_recovery_adapter.py` 与 `storage/live_calls.py`，沿用“关闭传输不等于免费、按 attempt 保留不确定费用”的语义；不恢复退休 metadata 账本。实现落在现有 R2 operations/shared capacity/correction/Policy/Workbench，旧失败始终可审计。离线验证结果、失败补验记录与源码绑定见 [X125–X126 验收记录](../evaluation/manifests/model-recovery-20261030.json)。

补审已付费且合格、但回执消费或正式发布发生工程故障时，先只读核对 `consumed_output_receipt` 和 `core_review_completion.progress`，再在隔离副本禁用发送、验证正式发布。`review_ready_for_gate` 表示检查已齐，不能当作已发布；只有原 `record_output` 和科学 Gate 成功才成为正式 Core Review。前驱已 `failed` 时使用既有 `--continuation-from` 工程接续语义，新 execution 保持同一 round、预算、来源策略及已授权恢复策略；不得改失败前驱状态、改旧 config、重开补审槽位或重买审核。消费重入使用原 child operation/attempt，确认费用、raw、请求、旧失败和原判断不变。单轮带回显、两轮部分补齐及发布中断接续的补验见 [回执维护证据](../evaluation/manifests/core-review-receipt-20261030.json)。

## X123–X124：不可访问来源自动重选与 parser 排队

来源获取失败由系统处理，不要求用户寻找或上传论文。CoreSet 尚未通过独立审核时，已接受清单中的来源出现 `access_blocked` 或 `retry_exhausted`，系统通过原 `core_sources_draft` 提出放弃该来源、保留较少来源，或从本轮冻结候选池选择替代来源；随后必须通过新的独立 `core_sources_review`。所有旧清单、Review、下载回执、失败、模型操作及累计费用保留。已冻结 CoreSet 不适用此修订路径；普通 Retry-After 等待继续按原来源重试协议处理。

`core-source-recovery/v1` 把前一清单与 Review ID、不可访问候选、原下载 job 和回执摘要放入系统构造的作者及 Reviewer 作用域。访问状态只约束可选来源，不能变成科学否决；新清单仍须说明问题覆盖与缺口。未通过新 Review 前不采用新成员，也不能直接进入 CoreDraft。最多 3 个恢复提案计入同轮累计额度，重启或派生 execution 不归零；重复未改变的科学提议继续复用原审核意见，不购买另一次投票。

若没有可选候选，或恢复提案额度耗尽且必要读取均不可执行，原 Policy 停在 `needs_resources`，返回 `source_recovery` 和 `resource_boundary`：具体必要来源、`no_accessible_candidates` / `exhausted`、已用/最大修订次数与 `user_material_required=false`。Workbench 核心来源面板显示同一原因及来源 URL。它不自动扩大候选池、预算或研究方向；已有 execution 的控制入口继续生效，补丁安装本身不恢复运行。

研究树复用原来源失败消解检查：只有已接受来源修订链明确绑定原下载 job 与 HTTP 回执摘要、该来源不在当前核心清单、且下载任务没有模型操作或子任务时，才允许保留该失败并继续切换研究路线。原 blocked 状态不改，其他任务和 unknown 仍经过原阻断检查。

parser 复用原 child 持有的 workspace 文件锁，容量仍为 1；争用该槽位的子进程排队，取得锁后才加载解析模型。`parser_config.queue_timeout` 默认 1800 秒，`timeout` 默认 600 秒，分别限制等待与实际解析，均须为正数且不超过一天。父进程等待期间复查原执行的控制与租约，pause/stop/租约失效会取消子进程；子进程退出释放锁。排队不重开下载、Admission 或 Policy step，也不增加模型调用；其他来源的下载和模型工作仍由原 worker 上限约束。

复用边界：本次扩展现有来源提案/独立审核、public-source-wait 和执行控制，不新建恢复控制器或费用账本。已检查归档的 `storage/user_materials.py`：其导入表绑定已退役 Repository，且依赖用户提供材料，不符合当前自动放弃/替换要求，因此不恢复该实现。实验准备的 ResourceBindingService 继续只服务实验资源。

X123–X124 验证当时，真实 focused execution 为 `waiting / revision 12`，旧 execution 为 `paused / revision 39`；这是历史快照。当前现场见 CONTEXT 的 X125–X126。运行时目录中的原数据和费用不因代码提交而变化。

## X120–X122：聚焦范围、并行批次与科研记忆

新轮次显式冻结 `edara.research-scope/focused-v1` 与 `source_selection_policy.max_sources=8`。执行配置必须同时冻结 `max_parallel_tasks=3`；实际并发取本地上限、冻结账户 `concurrent` 和任务数的较小值。旧 execution 没有该 scope 时保持原 12 篇、原 need 上限和串行路径，不能把新字段注入旧冻结配置。

核心来源 Review 通过后，系统生成 `process_core_sources` 批次，由既有 AdmissionRunner 处理每篇来源。原子证据批次必须由 Policy 从系统给出的 eligible target 中选择，每个 member 保留 exact target、need、scope 和 queries；worker 使用独立 SQLite connection/context，子任务按稳定 identity fan-in。单个技术失败不取消其他已发送任务，未消费的完整成功响应优先本地消费；unknown 仅在 X125 的原请求、关闭证明和纯模型权限同时成立时有界重试，其余保持原恢复边界。

`process_core_sources` 的成本预检不得构造普通 CoreDraft/Review packet；它只验证当前 round 的已审核来源清单。读取未筛查来源时必须绑定当前 exact `organize_evidence` Policy action、PolicyRun、action job 和已审核 batch，并与 ordinary `admit_evidence` 授权分开。batch 只返回当前没有 blocking source wait 的成员；access-blocked 来源保留原请求、回执、尝试次数和等待状态，不自动重试，也不长期占用后续 batch。X123 优先提供独立审核的来源修订；修订和必要读取均不可执行时才返回 `needs_resources`，不能把访问失败改写成 scientific gap。

X120–X122 验证时的历史快照：2026-10-30 真实 focused round `round-c464a27b297660d183de4b5d38898a4f` 已处理 7/8 个已选核心来源，实际并发使用 3 个 worker。最终两个公开来源被记录为 `access_blocked` 且不可自动重试，execution `exec-1cb92abd25434188a68839101c229f5f` 停在 `needs_resources`；Topic 结算 5,394,306 microUSD，保留原 unknown 771,860，新增 unknown 为 0。该边界不构成计划审核或科学完成。

每一轮 atom search 完成后先开放独立 Core Exploration。只有最新 verdict 为 `needs_more` 才能继续下一轮；`sufficient`、`gap` 或预算耗尽后不能再扩搜。每核最多 2 轮、8 个新查询、4 次完整读取和 2 次独立评估；整个 core evidence 阶段最多 120 个新查询、60 次完整读取。缓存复用不增加计数，失败查询和新提交按实际提交计数。

CoreSet 使用 10 个 core 为科学目标、20 个 core 为硬上限。少于 10 个时 CoreSet Draft 必须带 `core_count_gap`，独立 Review 接受后才可继续；超过 20 个直接拒绝。Core Exploration v2 的四类覆盖账使用 `found / not_observed / not_applicable / insufficient`，其中 `found` 必须引用本包 trace 中的查询、读文或事实。

Policy 默认科研记忆不重复列出完整 round、provider error、重试、stale 或格式恢复过程；只保留仍未解决且阻止下一步的稳定动作码。原始 jobs/calls/raws/processing 仍是恢复与费用权威，历史或细节通过 inspect 按需读取。旧 observation 不迁移、不改写。

`model-json-empty-key-member/v1` 只接受“逗号后空键冒号包裹一个对象数组元素”的单一结构候选；删除冗余 `"":` 后必须恰好形成一个完整 JSON 对象。完整 JSON、多个候选、非数组位置和仍不合法的结构拒绝。原 raw、processing failure、attempt 和费用保持。

来源待处理性能诊断应区分历史unknown与当前来源所属调用。反向祖先预选只减少无关历史读取，不能清除unknown或允许重发；正常pause排空后更新源码，再按原control_revision恢复已捕获响应。X75本次定向39项通过，真实只读结果等同，172条SQL减至4条。

完整settled响应若重复写入集合字段，先用原output-recovery-preview核对json-empty-members/v1的结构证明及pending状态，再由普通resume消费；不得通过json.loads的默认覆盖行为手工重写响应。仅在空占位结构不合法且剩余集合值唯一时追加本地回执。unknown、截断、不同非空值、兼容空值及标量判词冲突仍拒绝。单次原attempt与费用保留，后续模型Critic照常独立评审。

Core本地预览ready但尚无新processing时，正常resume应自动追加回执并消费原响应，无需先人工output-recover。核验原step由output_waiting正常完成、原call/attempt/费用不变，以及新增的processing与科学记录。不能以单独apply成功代替完整恢复入口验收；旧失败与已付重复选择继续保留。

已捕获核心探索意见若只因额外叙述字段阻塞，普通resume沿用本地R2解释和原unpublished消费者恢复。先用现有预览核对ready、原request/raw绑定及当前科学包；原回应、失败、费用和明确判词保持，补充理由进入可见的explanatory_annotations。此恢复不购买模型，也不能把needs_more/technical_wait变成合格。未知操作字段、缺少正式理由或判词、引用错误仍停在原校验边界。

尚未完成全核心阶段时，Policy提示先处理未合格核心；合格gap保留问题和限制，不要求先证明正面结果。新观察的可补证目标目录暂时排除已合格核心，全核心通过后恢复后续补证；完整历史和查看入口保留。已付选择仍按原冻结观察恢复，材料实际变化后原资格按原规则重新审核，不强制核心次序。

若保存的独立探索意见仅因非gap判词附带gap说明而阻塞，普通resume会按原冻结包重新验证，并由现有unpublished消费者保存原判词和全部字段。needs_more继续要求补证，technical_wait继续等待；不得通过删字段、改判词或重买意见来推进资格。

## X105 核心评估目标可见性

新Policy观察中的独立核心评估选项须带准确target_ref；多个评估不能只有相同说明和空目标。普通resume保留原冻结选择，新观察自动使用现有identity引用投影，无新CLI或人工替换决策。

若决策称仍需检索，应对照原付费packet中的search_obligations及评估Offer，不凭模型理由判断状态错误。新阶段提示建议先收集已可用的独立反馈，再决定同一核心的追加补证；提示本身不证明科学资格，也不保证模型选择。正常恢复继续已付任务，下一次观察采用新提示。

若原Policy已选core_exploration但旧最终验证器报action_reference_invalid at target，核对原冻结Offer、core_target与已付selection；类型登记修复后普通resume即可重放原有效选择。不得编辑target、删除原失败或重买Policy判断。只读完整validator通过只证明可以继续派发，独立评估结果仍待原消费者产生。

独立探索意见漏列事实已经准确绑定的Review ID时，原pending-output路径会用冻结包重新核验完整事实审核关系；不增加恢复命令或纠错调用。正常resume保留原gap/sufficient等判词、原引用、响应、语义失败与费用，再由原消费者发布。实际缺少独立Review、审核失效/拒绝或外来引用依旧阻塞，不能把“漏抄ID”作为补造审核的依据。

暂停在观察已冻结但Policy尚未发送的边界时，正常resume先比较已计算的当前科学快照；过期观察保留为stale，再观察并选择。该分支只适用于没有保存决策和任何decision/audit/action job的步骤，不改写已付决策、不处理unknown、不返还历史费用。已开始的任务保持原R2恢复协议。

## X119 与本地重复字段恢复

恢复原执行时，系统自动重新检查未完成的原子补证任务；旧stale原因保留在source_task_reconsidered事件中。无须修改状态表或发起替代补证。目标、引用、研究范围、来源及原R2权限依旧必须有效。完整JSON中的重复字段若严格同值，原消费者自动追加本地解释，无需output-recover人工调用，也不调用模型；冲突重复字段继续阻塞。

## X118 来源草稿的自动恢复

正常 resume 可消费已保存的来源筛选、章节选择及关系草稿结构失败。系统先核对原输入及交付 schema，必要时追加可审计的 contract_evolution，再在原 R2 槽/预算内派发有界纠错；不需要人工删除输出项或另开恢复 execution。暂停、预算不足、unknown 继续归原槽处理，不购买替代响应。有效的 insufficient、contradicts 以及独立 Critic 拒绝均不是结构纠错理由。新草稿通过结构检查后仍须独立审核。

## 当前执行：X114 主链修复后的 fresh 验收

2026-10-29 用户已授权：先修复审核后端点消费与已解析来源绑定，通过离线验收后，在同 Topic 创建新的 fresh-derived/v1 轮次并运行至首个合格 plan_reviewed。后文旧“不得 round-start”属于当时同轮续跑约束，不适用于本次已批准的新轮。

使用现有 round-preview → round-start → run。新 launch/config 在机器侧独立保存，保留原题及五份原始 PDF 哈希、模型角色、CPU parser、每 need 有界额度和 max_sources=12；不携带旧 execution 的工程前驱/运行身份，不复制旧 parser-cache、原子或科学结果。新轮启动与普通恢复仍共享原 Topic 账本及明确保留的历史占用；源码、配置或 CAS 状态变化后重新 preview。

启动前核对暂停状态、控制 revision、租约、在途和可用预算。通过唯一具名 tmux 研究会话启动，保存工作目录、新日志、execution/round 与恢复命令。首个核心完成独立探索评估后核对调用与费用，再继续科研链。未知送达不重发；预算不足、新费用未知或科学路径不能继续时停稳。普通工程失败先保留原记录、定向复现与修复，再走已有恢复入口。plan_reviewed 后停止，不进入实验。

来源返回值中的 extracted_evidence_ids 与 source job/result 是原始提取历史；evidence_projection 为当前源审核资格及拒绝依据。消费者追加 source_endpoints_projected，不编辑旧结果或手工补状态。零合法端点不等于科学充分或已审核 gap。

若Core审核回显内层系统ReviewPacket的packet_id，而原合同绑定外层任务ID，先用原output-recovery-preview检查output-review-packet-echo/v1证明；ready时通过既有output-recover绑定原raw_id/request_hash追加解释，然后恢复原执行。该解释只把精确、同包的系统ID移入元数据，不修改审核正文或判词，模型调用数为零。外来ID、改变的包/合同、科学字段同名或正文不合格仍阻塞；不得自行删除回显或重买独立意见。

若关联草案的有界纠正因execution_parent_conflict在发送前停下，核对原纠正槽和父任务。X60维护通过引用已绑定任务作用域修复集成错误；正常resume复用该槽和原提取/关联响应，既有槽若已有unknown请求仍不得另发。无需改数据库父节点或新增执行身份。

## 当前入口：同Topic同轮接续与已完成处理复用（P333-X103–X111）

本轮重建核心集合并重跑Idea→Method→Proposal→ExperimentPlan，旧线保留且不再追加科研调用。旧科学轮的resume或engineering continue不能代替研究轮次切换；当前fresh轮次已经创建；X111复用该轮已完成且身份/范围一致的解析、抽取、核验与原输出，只为尚未完成的必要工作派发，不再round-start或新开预算。processing_policy=fresh-derived/v1、material_carryover为空，input_document_sha256s列原始PDF；不得复制旧parser-cache或采用旧原子/证据链/模型响应。旧Idea/Method/Review只作历史。新TopicPlanner和启动Audit已在本轮完成，新策略为topic-core-first-atom/v2，终点research_plan/plan_reviewed。

已完成fresh单题、双题并行、一次冻结完整framework回归及失败后的定向补验；X107加入前完整Registry为221条通过。真实fresh轮次的初筛缺项已补齐，恢复读取耗CPU后技术暂停revision3，当前已完成读取复用及生产消费接线的定向检查。当前X107登记、组合消费和真实恢复分别记录，不把已有离线通过当作真实链完成。旧paused/revision8不变，不进入实现/资源准备/实验、不真实多题、不追加预算、不提交/push。

切换前预算基线为已结算0.821652美元、保留占用0.771860美元、可用18.406488美元，总上限仍20美元。后续读原Topic的R2实际账本，不把新轮次当新预算。原HTTP400只按精确授权承接，不重发、不手填零费用，新unknown无自动例外。该精确承接覆盖已授权fresh轮的启动规划与后续Policy，仍止于plan_reviewed。fresh_search_allowance明示本轮有界新增补搜工作；旧轮次/查询/读取/费用保留并累计，同轮别名不能重开工作上限。

首次创建研究轮次的薄服务器入口如下。当前fresh轮次已经完成这些创建步骤，本次恢复不重复执行round-start。变量来自核对后的机器侧配置，材料清单只列原始输入/来源，不放旧科学输出：

```bash
"$EDARA_ROOT/runtime/core/bin/python" "$EDARA_ROOT/runtime/ops/run_research_plan.py" round-preview \
  --launch "$EDARA_ROUND_LAUNCH" --workspace "$EDARA_WORKSPACE" \
  --execution-id "$EDARA_PRIOR_EXECUTION" --expected-control-revision "$EDARA_PRIOR_CONTROL_REVISION" \
  --report "$EDARA_ROUND_PREVIEW"

"$EDARA_ROOT/runtime/core/bin/python" "$EDARA_ROOT/runtime/ops/run_research_plan.py" round-start \
  --launch "$EDARA_ROUND_LAUNCH" --round-preview "$EDARA_ROUND_PREVIEW" --report "$EDARA_ROUND_RECEIPT"

"$EDARA_ROOT/runtime/core/bin/python" "$EDARA_ROOT/runtime/ops/run_research_plan.py" run \
  --launch "$EDARA_ROUND_LAUNCH" --workspace "$EDARA_WORKSPACE" --round-id "$EDARA_ROUND_ID"
```

round-preview用SQLite mode=ro/query_only核对契约、mandate、预算、租约/在途状态与材料，不创建执行、不注入凭据。round-start仅提交既有R2 local命令记录新范围，不派发Policy或加预算；幂等绑定原preview，源码/配置/材料改变需重新预览。run才提交本轮唯一的现有runtime build→PolicyLoop，不增加调度器或账本；重复run不会自动重开，新轮次不能带engineering predecessor。全新Topic仍先bootstrap，再通过同一round服务进入Policy。

工作台的/rounds、/rounds/preview、/rounds/start和/topic-core复用相同服务。round_id选择当前或历史，legacy为未分轮只读历史；URL、草稿和阅读位置分开。创建轮次和启动研究是两个动作。首屏列本轮核心探索和当前引用闭包，完整成员/筛选/去重/未知/技术等待与原审核点击后读取。

独立Core Review通过后自动继续，无人工确认。每个核心完成必要检索、正文核验、关系审核及处置后，由独立评估确认充分或带边界的缺口；技术等待、来源审核与轮次上限不能代替探索评估。当前fresh-derived/v1不采用旧A3链或旧partial作为新科学输入；旧材料保留为历史，原need责任、次数和费用继续累计。只恢复本轮已保存响应，当前必要查询按本轮实际回执推进。

短别名解释只匹配原冻结目录唯一声明字段，在临时副本验证零发送和原账本不变，不改Reviewer理由/评分/判决，不据此续跑旧科学线。首条合格plan_reviewed后停止，合并一次终态审计与保存证据重放。

## atomize字段无损解释（X54当前维护）

当原完整settled响应只把声明的limitations列表写成非空singular limitation且plural缺省，使用现有output-recovery-preview/output-recover与原operation/raw/request hash绑定，追加output-atomizer-limitations/v1本地解释。原字符串全文成为一个列表元素，不选择双字段、不补科学内容、不发送模型；section_title仅沿用既有冻结metadata echo处理。当前只读preview保留3 atoms/1 statement及全部限制，实际apply/消费另留回执。证据new-round/atomize-field-recovery；新测试引用在current-capabilities-v1.json#atomize_field_recovery，X54历史验收不变。

## 历史 v6 单轮 CoreSet Review 补缺（P333-X113）

使用core_review_completion.completion_basis/build_authorization核对原完整settled响应与准确缺项，通过既有R2 correction提交独立core_review_completion_authorization，wire为output-correction/v6。冻结原request/raw/contract/profile/round/CoreSet/报告、原findings和missing_checks摘要及一个child；不能用paper_selection授权、改已有判断、重买整份意见或因unknown再开槽。补充仍可needs_revision，组合任一负评即needs_revision，所有原Core Review Gate照常执行。

X116允许从部分准确绑定的分组意见派生缺项：同组论文的另一章节不会自动补成准确引用；缺失的非core声明同样进入补审。先核对冻结packet与当前CoreSet一致、原完整settled响应和缺项失败保留，再使用同一预览、预算、原Reviewer profile及单child。没有准确支持的整组、单原子错绑或引用另一论文不能获得这项权限。补充可以拒绝；恢复本身不发布CoreSet，也不授予Idea或Plan资格。

完整原packet只出现一次，旧Reviewer判断文本不发送，服务器保留hash。原成功调用实测input/output为385161/4453 tokens；补充wire比原请求增加29061 bytes，这不是新的token计数，capacity仍unverified。报价上界173535 microUSD与实际费用分开；原Reviewer profile不变，预算仍用原Topic/run/action范围。

actual-completion-proof.json记录child call-c6f2145cdfcb970c17c28842、exec-86177a57a14a44d2b561527a869aecd2仅1 attempt，settled46824 microUSD；原5 findings不变，追加21 checks后组合accepted。该proof时正式CoreSet记录尚未发布；随后actual-core-set-frozen.json记录正常pipeline正式消费原5+补21组合Review并accepted冻结13核心/3 coverage gaps，记录为core-record-cfc640aeab51172f7ddd42225780c307。resume-progress-22.json显示进入core_exploration、13 required/0 reviewed、usable_for_idea=false；进行中的目标绑定查询不按全局失败处理。

## 来源Review显式引用恢复（P333-X112）

保留source-review-reference-recovery中的原failure/raw/费用。复用现有Policy CLI的output-recovery-preview（--workspace、--operation）与output-recover；后者必须绑定--raw-id、--expected-request-hash及--idempotency-key，经既有local R2执行，重复命令幂等。只有同round原输入SHA、ingestion/parser provenance和第一页arXiv身份能在原冻结目录证明唯一selected工作对应时才可解释/findings候选引用；不得手改packet/schema/判词/理由/顺序或重买独立意见。

原actual-preview.stdout保留ready及尚无processing的只读停点。随后actual-apply-proof.json记录真实CLI已apply、追加processing解释，原历史逐行保持、单次attempt不变、新模型调用0、预算不变；该apply快照的正式source_review_record_count为0、publication_allowed=false；后续actual-source-review-publication.json记录正常pipeline于05:43:15正式发布accepted，原Review仍1 attempt/0.033738美元。apply后仍须通过consumed→unpublished→record的原消费者与科学Gate，原needs_revision不能升级为accepted。selected版本未知，工作引用解释不授权正文、原子缓存或来源读取替换；保存解释再次使用时会复核原parser制品。

同期内部读取修复仅在resolved round之后对allows_paper纯bool helper复用既有memoized_read，不把默认sentinel直接做digest，不改权限或packet。5项定向检查与只读28篇矩阵、core_sources_review包逐字节一致证据见new-round/snapshot-profile-20261029/optimization-verification.json；这是普通缓存修复，无新科研权限。

## 本轮核心来源上限与同轮接续（P333-X111）

新冻结配置声明source_selection_policy={"protocol":"topic-core-sources/v1","max_sources":12}；上限可显式降低，不要求凑满，种子也必须被模型选中并经独立审核。保留完整原相关候选，不能手工把accepted改成rejected、把未选来源标成处理完成，或把已处理来源直接塞入核心。输入保留完整候选池和原判断，但选择输出只需列选中core及必要的显式辅助/候补，Review逐选中core覆盖四维；未列候选保留原判断并由系统标为unselected，不重新购买全池分类。先完成来源选择/独立Review，再处理必要核心来源，最后原子去重与独立CoreSet审核。

对于当前round的暂停执行，先调用research_rounds.source_selection_transition_preview(conn, request)。request精确绑定predecessor_execution_id、predecessor_config_sha256、expected_control_revision、round_id、source_selection_policy、authorization_id、authorization_sha256及reason。核对预览后，apply_source_selection_transition(conn, preview, idempotency_key=..., actor=...)走现有Runtime.submit事务，追加新执行并将原paused父执行合法stop；source-selection-transition/v2为新command派生独立policy_run_id，科学配置只增加策略和过渡证明、更新engineering_predecessor。相同幂等请求返回原接续结果，不能多开激活；旧execution/config/响应/费用不改，旧resume也不能绕回失效权限。CLI的--continuation-from继承source_selection_policy，但不复制一次性source_selection_transition。

v1已保存回执仍按原幂等key返回原执行，不重新解释。若该执行尚未启动且旧Policy run身份会冲突，使用execution.retained_liabilities.unstarted_replacement_preview(conn, request)与apply_unstarted_replacement(conn, preview, idempotency_key=..., actor=...)；request绑定predecessor_execution_id、predecessor_config_sha256、expected_control_revision、round_id、authorization_id、authorization_sha256及reason。unstarted-policy-replacement/v1只允许queued/run且无started_at、owner_epoch、子job、所属PolicyRun/operation/attempt、有效租约或额外unknown的精确未启动范围；新command仅派生新run身份，原科学配置/profile/round/预算/retained保持。同一R2事务停止原queued执行、创建替代执行并追加回执，禁止手改原状态/config或伪造失败。

接续必须处于无在途、无有效旧租约且尚未冻结CoreSet的同一round，预算、profile、终点和原retained授权不得扩大。原0.771860美元责任继续计入20美元Topic总额，其他unknown没有新例外。已有完整同轮来源处理在原身份与范围核验后复用；未选辅助/候补的等待不阻塞核心形成，选中来源自身的技术等待仍保留。通过来源Review不能代替CoreSet审核、逐核心补证或科学接受。

首屏分开看相关候选、核心论文和核心原子；来源Review通过前不显示“处理完成”比例。审核后processed/pending/technical_wait只统计必要核心论文，详情保留完整选择、覆盖缺口和独立理由；未列入候选单列原相关性判断及理由，不把unselected解释为新的拒绝或辅助评级。切换前账本/control见core-source-limit12/pause.json；实际preview/apply和run-binding-repair/actual-replacement-apply.json、post-apply-proof.json记录原回执保留、新exec-e4d153已queued及旧行/费用不变。worker-start.json记录后续唯一worker已启动，new-round/resume-progress-11.json核对running/有效租约；真实首个plan_reviewed仍需终态回执，不能用离线通过代替。

已结算Policy响应若只因reason消费者隐藏长度上限而未发布，按原schema核对并复用完整保存响应，不缩短理由、改请求或再发模型。此前call-9a749143cefba0e5314cc812在paused/revision1等待正常消费；policy-reason-recovery/pause.json保留原2250字符、失败和账本，恢复回执由主执行另记。

已捕获且结算的core_sources_draft若因结构身份判重或部分覆盖/剩余缺口消费失败，保留原raw、packet、科学字段、失败和费用，先按原scope做本地验证。source-draft-consumer-recovery/actual-current-packet-reuse-proof.json已证明当前精确包可复用call-8bee5eca2139a4710d2f837f，模型调用需求0、库变更0；由主执行按现有失败前驱协议继续并正常消费，不重买草稿，不把本地校验视为来源Review accepted或CoreSet冻结。

source-draft-consumer-recovery的零发送证明只覆盖原响应复用；后续source-draft-publication-recovery补验正式发布边界。不要删除limitations默认值或改写raw来绕过比较：由record_output对两边使用同一validator后精确比较，继续保留原失败。临时SQLite已验证原捕获→unpublished→R2接续→唯一正式草稿记录及幂等重入；真实原调用双边规范化相等的只读证明不等于已在生产发布。主执行按原failed predecessor接续后另留真实发布/独立Review回执。

当前必要来源处理应核对原精确admitted子项，不因其所属atomize job为partial而重买或重跑，也不能把partial整体改成done。若candidate_id和paper_id同时存在，读取Offer按二者共同匹配；只有当前pending必要来源的访问等待可令source_reading停于needs_resources，非核心旧等待不删、不答复为资源已提供。selected-source-wait-recovery/actual-readonly-stage-proof.json确认原partial/rejected及3个非核心等待不变，12/12处理完成、core_draft合法；仍须CoreSet独立审核，Idea Gate未开放。

## 公共PDF访问等待（P333-X110）

先查看来源级public-source-http/v1回执或明确标为历史诊断的记录。普通202/429有有效Retry-After时保留retry_at等待；挑战、权限或无提示的响应不自动重试。旧HTTP202/header观察只能离线分类为访问阻塞，不能伪造为新GET回执、成功PDF或已提供资源。保留旧失败和needs_resources问题，不手填answered=true。

等待来源从当前可执行窗口后置，其他合法已选读取继续；全部必要读取均不可执行时才保留needs_resources停点。共同Admission预检约束Policy、直接CLI和原子补证，按同round/规范URL的终态HTTP回执累计最多3次，跨job/execution不重置；到期重试仍需原授权、当前控制及预算。挑战不破解、不伪装，来源等待不是科学拒绝或读取完成。

X110当时的真实只读核对原问题SHA及answered=false不变，85项已选/78项待处理完整保留，12项其他来源可执行；实际恢复另由主执行留痕，不把本轮零GET测试表述为真实下载成功。

## 已选来源读取与旧查询核验（P333-X109）

X109原策略先检查完整已选集合和pending_refs，再看默认窗口；X111启用后仍保留完整相关性处置，但必要读取只来自独立审核的核心来源集合。窗口优先当前轮已选未处理来源/sections，其余通过原分页读取。没有原文、来源技术等待或待审核不能用普通Topic搜索反复重筛来掩盖；有明确科学反馈/实际源缺口时仍按现有入口查询。核心未冻结时不把未来atom_search_required作为普通检索理由，不能跳过读取、核心独立审核或逐核心探索。

对已执行的普通查询，用原R2冻结选择包与实际query/round关联核对历史事实；不要因当前其他Offer的阻塞变化重建旧菜单并删除旧查询资格。新派发仍走当前菜单/直接入口门禁。当前只读核对保留33条原query、5个已执行search step及原partial，初始Topic Gate已由真实回执证明；search_disposition_required与topic_source_reading_required仍分别保留，不能把它们改为全部完成。

对暂停步骤中已captured/stop/settled的原Policy选择，先核验原R2请求/raw/profile、原选择包及selected Offer：只有所选项本身按原observation仍完全一致并enabled，才可在正常发布控制下零发送消费。其他未选项漂移不要求重新付费选择；无raw/not_sent/unknown/selected变化不得采用此路径。恢复后实际派发继续通过当前fresh Gate，原step、prompt、request和费用不改。

## 保存assessment的本地JSON恢复（P333-X108）

只对原完整捕获且已结算的响应先做只读preview；未知、截断或不能完成唯一最小结构证明时不恢复。 CLI恢复配置只冻结原operation所属execution的round_id；历史round不能因当前活跃round而被替换绑定，提交前仍拒绝不活跃范围。新规则仅删除经证明冗余的容器closer，保留原字段、标量和三方科学结论，不填补缺项或修改verdict。使用原R2本地recover_json追加独立版本的processing，再经合法原消费者或continuation消费；旧v1回执按其原processor固定重放。恢复不发模型、不改变原费用，后续仍需原科学Gate。

当前保存assessment的临时副本已完成零发送R2验证，真实库只读preview为ready；实际apply仍由主执行另存回执，不能把preview当作原库已修复。此JSON问题与新Core筛选缺项分别处理。

## 未发布论文初筛补漏与Policy等待（P333-X107）

先只读核对当前round、控制revision、无在途调用/有效租约、原响应结算与完整性、尚未发布Core记录及原Topic剩余额。由build_core_completion_authorization生成精确missing集合和已返回项摘要；使用正式output_correction执行及独立冻结的单次C2许可，不修改旧合同，不从旧format allowance推导新科学权限。

新恢复配置显式声明core_completion_transport=missing-items/v1。output-correction/v5保留原完整候选输入与Topic筛选规则，模型仅返回缺项；系统确定性合并原结果，再验证完整候选集、原项不变和当前packet。发送前对最终wire、输出上限、上下文和含保留责任的R2报价做零发送检查；容量/预算不满足时不分配发送槽，不改成截断材料或新开额度。

完整C2输入仍超出原profile的输入+最大输出总窗时，可在新执行中冻结core-completion-output-cap/v1及derived model config，仅降低该child的max_output_tokens，不改原模型/账号/价格或全局max_available/v2。薄入口run_core_output_repair.py按最终完整wire、固定token、原margin计算输出上限并重新预检/报价；R2再次核验derived profile，原操作不改。新351候选的只读预检为773104字节wire、1024固定token、221776输出上限及4096余量，共1000000；报价上界566132 microUSD，实际调用与结算须另记。

原操作与合法consumer绑定先提交，再调用原C2引擎；已捕获响应优先本地重放，unknown不盲重发。完成后由consumed_output_receipt重算缺项投影及合并，正常Core消费入口检查同round/packet后发布；补漏本身不授予独立Core Review通过。随后恢复现有fresh轮次的Policy，源码改变按现有工程前驱协议保留失败与累计费用。

Core原输出由execution/output.py纳入output_pending；当前轮的合同用于判断stale，原历史标签保留。没有独立可推进工作时，既有Policy等待门禁在下一次付费选择前停止；确有独立来源准入等动作时仍可执行。不能仅把菜单变灰就宣称已消除空转，也不手改pending或科学成功状态。

恢复读取复用既有scoped_read/memoized_read，Core pending每次只核验一次saved response，不再重复通用预览；缓存仅限当前只读事务，跨事务、round或写入后失效。正常organize_evidence通过unpublished_output按同round、精确system/packet/role定位唯一原操作，资源/费用预检和实际消费均复用核验后的C2；经R2 continuation发布，不能手动插入Core记录或再次购买筛选。

## 保留占用后续跑（P333-X102，历史工程续跑）

用户已明确允许本轮已捕获的上下文拒绝请求保留全部0.771860美元占用，不等待官方账单，在原20美元Topic总额内继续到首条`plan_reviewed`。这取代X101阶段对此单笔责任的停止要求；不代表确认免费或授权其他未知请求。

先保存用户授权和原请求证据，再把精确许可冻结进新的工程续跑配置；保留旧launch/config和失败execution。只读preflight与实际continue调用同一核心验证器，验证原请求/响应、前驱祖先、完整占用及未变的Topic上限。验证通过后用现有一次性successor执行新修正请求；旧请求不得再发，不能通过新Topic、grant、清零或结算占用获得新额度。

后续工程续跑只能显式继承本笔已核验许可；遇到新的未授权unknown或无法证明的传输结果仍停止。工作台分别保留Topic累计责任与新执行状态，旧失败记录留在历史。旧paused/revision8和实现/实验禁区保持。

## Policy输入超限与未确认计费（P333-X101，历史停止现场）

收到保存完整的HTTP400上下文拒绝时，区分传输和计费：`response_captured`说明收到明确响应，`billing_unknown`说明响应没有可验证计量。错误消息中的输入估计和请求输出上限不是实际计费用量。原operation、attempt、raw和settlement保持不变，不手工写零费用、释放hold或重发。

本轮新题已完成普通Topic检索和一个原子需求的三轮补搜；下一次Policy因重复历史输入超限停止，尚无Idea/Plan。修复只为新请求建立紧凑投影并离线验证；按用户已定边界，未确认的计费仍阻止真实续跑。既有`reconcile_evidence`只重放saved_raw，不接收手填cost；只有请求级可信计费证据或用户明确改变停止边界后，才另行完成相应可审计恢复。原20美元累计上限、旧暂停课题和实验禁区不变。

## 公开PDF等待的恢复（P333-X100）

多平台检索可能返回非arXiv公开PDF。获取失败属于资源/工程等待，不是科学否定。修复下载器后优先使用原execution的正常resume，保留原配置、query、screen、round和read；不得为绕过等待而换Topic、改状态或重开额度。

X117补充DOI落地页路径：仅准确DOI元数据与唯一citation_pdf_url可继续一次有界公开下载，不推测文件URL、不爬取网页、不转交Cookie或凭据。回执保留页面hash和声明。旧200 HTML/pdf_invalid且没有新解析能力标记的DOI失败可在正常来源访问检查中获得一次技术重试；新回执无论成功失败均标记能力，失败后继续等待。该资格不适用于挑战/权限响应，也不授予模型unknown重发。只有最终PDF完成原解析、来源审核、关系Critic及探索Review后才可能有科学资格。

本次源码核对确认：R2/Policy冻结配置与操作请求，runner另记录源码身份；没有以source_version()作为全局执行门禁。兼容消费者修复可以在记录源码前后身份并通过恢复测试后使用原等待execution，不能把allow_new_version当源码开关。终态工程失败仍使用已有前驱续跑协议。

## 来源关联工程恢复（P333-X99）

Linker引用类型错误不能通过人工换ID或丢边修成成功。新合同在既有纠正引擎内最多两次留痕修稿；旧合同失败通过明确工程continue进入有来源的新任务，不重买已完成抽取，不手动从旁路执行科学阶段。首轮新题在来源准入停止，费用0.018930美元且无hold/unknown；原失败副本与补验分别保存，不能记为首次无失败完成。

## 原服务器首轮执行（P333-X98，历史v1）

用户已授权先修复并完成离线验收，再自主启动AI Idea Bench source_index=3234/physical row341“推理时计算扩展”。新workspace与旧研究历史隔离，终点research_plan/plan_reviewed，累计Topic上限20美元；启动、失败、修订与有来源工程续跑共用该额度，不执行grant。旧paused/revision8案例不恢复；不提交或push，不执行实现、资源准备、Docker/GPU或subject实验。

该历史首轮显式启用topic-first-atom/v1；后续全核心运行冻结为v2，当前新轮次默认使用顶部所述v3。仍使用PolicyLoop，不使用旧bench run-row的P2→P3→P4b入口。普通Topic检索和正文依据准备后可形成Idea草稿；完整实际依赖的定向补搜、处置和独立审核在科学晋升前完成。技术失败不能当无结果，检索完成不能当科学通过。旧冻结任务不自动补字段、重审或变更历史。

采用已登记DeepSeek作者/Policy与GLM审核/证据角色，Proposal沿用三个Reviewer槽位、Plan单人Review。模型凭据只从明确机器侧文件加载，不进Git、参数日志或报告。Semantic Scholar/OpenAlex/arXiv共同检索，Crossref用于metadata；2024年至运行日优先，允许回溯经典，完整公开正文可读取。每个平台的失败和限制都保留，不把多平台返回量误作独立证据数量。

独立tmux薄runner只调用现有bootstrap→runtime build→PolicyLoop。真实启动前检查配置/价格/凭据引用与材料摘要；源码修复后优先恢复原响应或使用有前驱的工程续跑，保留同Topic预算。unknown 不盲重发，纯模型临时故障按 X125 的冻结/追加策略有界恢复；达到预算或不可核实付费状态时保存等待，不追加授权。单题成功后停止；本轮不启动真实多题或完整benchmark外评。

## 计划评审目标的原离线阶段（P333-X97，历史）

当前目标到 ExperimentPlan 设计及独立 Review，不需要先取得 Docker 入口。先以新 Topic、独立 workspace 和明确额度完成单题，再把明确列出的新 Topic 放入现有批次；第一条合格 Plan 后该题停止，不比较所有分支。真实模型 Topic/benchmark 条目和 API 预算尚未确定，本轮只有固定响应与临时 SQLite 验收；旧 paused/revision8 案例不恢复、不加入批次。

工作台执行 profile 选择“实验计划独立评审通过即停”，保存 `research_plan` 与 `plan_reviewed`。live 配置仍须具备研究作者、Plan Designer、审核及原研究阶段所需的三个 Reviewer 槽位，Plan 本身采用单人独立 Review；不需要 Implementation、实验 Backend 或计算授权。收窄目标时移除实际 preparation/experiment/backend/resource grant，前瞻设计元数据保留。预览只检查配置；当前用户未授权创建真实研究批次。

验收顺序、精确源码与历史失败见[本轮记录](../evaluation/manifests/plan-review-offline-20261027.json)。多题结果逐项检查 `goal_verified` 和 `completion_origin`，不能把 `prior_topic_record` 混入本次新成功率。冻结的已有树不能直接换目标；未来实现/实验须另行设计明确的授权和成果交接，不使用改 profile 或恢复旧暂停任务代替。

当前登记一致性已修复（P333-X96）：完整211条校验通过。历史来源、当前引用与dirty输入快照分别核验，原验收结果及旧基线保留。详情见[登记修复报告](../evaluation/manifests/registry-repair-20261027.json)及[evaluation说明](../evaluation/README.md)。下方历史段落中的Registry阻塞不代表当前状态；当前课题继续paused/revision8。

完成 Plan 后接续准备：先对原精确 Plan 执行 `preparation_authorization_preview`，通过正式 human `experiment_authorize(scope="preparation")` 命令追加授权。随后使用 `policy.preparation_handoff.preview(conn, completed_execution_id, preparation_config, budget_microusd=remaining_cap)` 与 `apply(..., idempotency_key=...)` 创建同轮次后继 Policy。配置保留原来源/研究范围/费用绑定，增加实际准备角色与有界工具配置；预览和应用检查当前 Review、依赖、控制、预算和 unknown。后继 execution 由现有 worker 接管，重复 apply 返回同一个 execution。该入口不重开已完成 run、不授权实验、不释放旧占用；与终止路径缺陷的 `research-route-continuation/v1` 用途不同。

## Linux 远程开发与迁移（2026-10-27，工程验收完成）

当前已授权本地收尾、代码和完整研究历史迁移、Linux 环境准备、离线工程测试、已有论文副本解析及工作台验收。服务器将作为活动开发位置，本机保留 Codex、VS Code 和浏览器；本地原文件先全部保留。当前研究案例继续 `paused/revision8`，不恢复、不加入批次、不调用真实科研模型，不运行真实 Docker/GPU 实验，不追加预算，不提交或 push。本轮已完成分批校验发布、快照恢复、SSH重连及工作台重启检查，本机旧工作台已停止。原源码、研究数据和历史失败继续保留。详见 `current-capabilities-v1.json#server_migration_validation`，机器侧完整证据位于 `data_root/migration-20261027`。

本轮Linux完整framework首跑1931通过、18失败、1跳过；修正过时fixture/测试依赖后，原18项与Linux路径/解释器边界组合41通过。首轮失败及补验均保留，不能表述为一次无失败全量回归。真实库首屏81,986字节，服务器连续请求中位1.7332秒，SSH隧道中位1.9679秒；43页PDF完成CPU解析。完整历史10类及5份来源文件核对通过，原库、暂停revision8和预算未变。

迁移修复保留Linux虚拟环境的解释器入口；外来Windows绝对路径保留为历史地址并标为当前宿主不可达，不猜测替代文件。已准入内容继续由原blob及SHA256定位。旧profile和配置不覆盖，新Linux parser清单独立保存。六个Model版本和两个Execution版本已核对，凭据未启用；实验Backend仍待负责人提供。

### 目录、环境与开发入口

由操作者将 `EDARA_ROOT` 设置为自己的持久化项目根。代码位于 `$EDARA_ROOT/repos/framework`，旧系统参考位于 `$EDARA_ROOT/repos/legacy`，完整研究工作区与验收证据位于 `$EDARA_ROOT/data`；Linux 环境、启动配置、缓存和日志位于 `$EDARA_ROOT/runtime`。不要把唯一代码或数据放在容器临时层或 `/tmp`；持久化挂载本身不替代独立备份。

每次通过已确认 SSH Host 连接后先核对 `hostname`、`pwd`、branch、HEAD 和未提交修改。切换验收完成后只在服务器活动工作树继续开发，本地副本作为迁移前备份。VS Code Remote-SSH 打开同一远程目录；无需同步另一份活动源码。

本次框架环境使用 Python 3.13.5；不能仅凭 `requires-python >=3.10` 就认定容器自带 3.10 已经过当前全流程验收。使用已有 extras，保留依赖约束：

```bash
cd "$EDARA_ROOT/repos/framework"
uv venv --python 3.13.5 "$EDARA_ROOT/runtime/core"
uv pip install --python "$EDARA_ROOT/runtime/core/bin/python" -e '.[framework,experiments,ui,dev,ui-test]'
uv pip check --python "$EDARA_ROOT/runtime/core/bin/python"
```

PDF parser 单独安装于 `$EDARA_ROOT/runtime/parser`。复用原模型文件须先核对来源与文件摘要，再生成绑定 Linux Python 和实际依赖的新环境清单；旧 Windows 清单原样保存，不能直接冒充新环境。重建过程记录软件和资源的实际版本，不为安装成功随意升级项目依赖。`experiments` extra 提供框架需要的 Python 库，安装它不代表实验 Backend 已接通。

使用持久化目录设置 `UV_PYTHON_INSTALL_DIR`、`UV_CACHE_DIR`、`TMPDIR`、`PLAYWRIGHT_BROWSERS_PATH` 等本机配置；不要复制 Windows 虚拟环境、缓存或 Docker Desktop 数据盘作为 Linux 运行环境。模型 profile 保存版本与凭据引用，凭据单独配置且不进入仓库、报告或日志。新环境记录自己的 `source_version`；不改写旧 run 的冻结身份。

测试继续复用受管入口，临时目录置于仓库之外：

```bash
export EDARA_TEST_ROOT="$EDARA_ROOT/data/test-sessions"
"$EDARA_ROOT/runtime/core/bin/python" tools/test_runner.py run -- tests/framework -q
```

先执行受本次变化影响的定向用例，再对同一冻结源码执行 Linux framework 回归，保留首轮失败和补验记录。Linux 浏览器测试使用 Playwright Chromium，不沿用 Windows 的浏览器 channel 配置。PDF 解析只读已有论文副本，产物写入独立验收目录，不写原研究库。

### 工作台、SSH 隧道与进程生命周期

复用同一个 `edara-ui` CLI；FastAPI 同时交付静态前端和 API，无需另设 Node 服务。启动前核对 data-root 及挂载 workspace 的迁移校验结果：

```bash
"$EDARA_ROOT/runtime/core/bin/edara-ui" \
  --data-root "$EDARA_ROOT/data" \
  --workspace "$EDARA_WORKSPACE" \
  --host 127.0.0.1 --port 8781
```

`EDARA_WORKSPACE` 是迁移清单中明确指定的历史工作区；有多个时重复 `--workspace`。目录命名和启动参数属于主机配置，保存到 `$EDARA_ROOT/runtime/ops`，日志写入 `$EDARA_ROOT/runtime/logs`，不写入版本库。后台服务采用明确命名的 `tmux` 会话；启动入口应检查重复进程、记录状态并提供停止方式。SSH 断线后已经启动的服务可以继续；容器重启后重新核对目录和状态，再显式启动工作台，不假设有 systemd 或自动恢复研究授权。

工作台启动时发现 data-root 中存在 `batch-registry.db`，会启动已登记批次的恢复服务。迁移接入前必须核对原 registry 是否存在及有无可运行队列，不能将测试 registry 混入正式根，也不能创建替代账本掩盖原记录缺失。挂载一个暂停的历史 workspace 本身不会将它加入 DFS 或批次。

迁移验收仅执行 GET 和 SQLite 只读检查。**当前 CLI 没有全站只读模式**，挂载历史 workspace 后仍存在编辑、审核和 resume 等写接口；不配置模型不等于禁止控制写入。不要在验收中调用这些接口。

本机转发端口 8782，避免与迁移前本地工作台的 8781 冲突。`<ssh-host>` 使用操作者已确认的 SSH 别名：

```text
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8782:127.0.0.1:8781 <ssh-host>
```

浏览器访问 `http://127.0.0.1:8782`；也可用 VS Code Remote-SSH 的端口转发。前端代码保存在服务器，网页仍由本机浏览器渲染，数据库和 API 计算在服务器运行。UI `run_id` 由 workspace 绝对路径生成，迁移后入口会变化；保存新旧路径及网页入口映射，不为沿用书签改写研究 ID。

### 数据复制、验收与本地保留

迁移清单必须覆盖当前 dirty/index/untracked、Git 历史及有价值的旧 worktree；不能用 clone 替代尚未提交的工作内容。历史工作区整体复制，包括数据库、`blobs`、输入和实验资产；原响应、Review、失败、费用、旧绝对路径与冻结配置原样保留，不做盘符批量替换。旧 worktree 的路径绑定及未提交内容单独核对，不在本地 prune、reset 或 clean。

按批次传到新的 staging 区并逐文件校验 SHA256，校验成功后再发布到正式位置。SQLite 只在确认没有 writer 的窗口复制，并保留必要 WAL；存在写入时先处理一致性，不能把一个正在变化的文件当作完整备份。源库不做 checkpoint 或 VACUUM，完整性检查在服务器副本执行。测试报告及失败证据先分类保存，可再生成的临时副本不必变成服务器正式运行数据。

验收分别报告环境安装、工程闭环、工作台、PDF 解析、模型配置与实验 Backend，不把网页可访问当作完整研究可运行。当前暂停案例须核对 `paused/revision8`、148 operations、150 attempts、16 科研版本、16 Review 及原预算。实际打开来源、响应、Review、失败、费用和超大历史字段；新 DFS/批次闭环只在独立固定 fixture 中验证。

首屏沿用 X95 按需历史契约；分别测服务器 API 和 SSH 隧道下的一次首次访问及五次连续访问，记录响应字节数与延迟。原真实库单读中位约 10.45 秒只作同条件迁移比较，不能以更强硬件推断已提速。切换还须验证 SSH 断开/重连、工作台停止/重启、两次独立开发会话及一次快照恢复。旧案例保持暂停，不以恢复科研任务代替稳定性测试。

本地全部副本暂时保留，切换后才停止本机工作台。后续按具体清单审查可重建环境、缓存和测试副本；真实历史与用户文件须有已验证的独立可恢复备份才讨论清理，不设置自动删除。

### 实验 Backend 负责人对接要求

个人容器可见 GPU 不等于框架已有实验执行能力。先核对已授权的实际环境；Docker socket 或 SSH Docker 是已有选择，用户排除 SSH 时不反复索要另一台主机。已有外层 Linux 容器可使用显式冻结的 NsJail 本地 CPU 适配器，先做真实隔离探测；不能替换成直接执行任意宿主代码。

负责人需明确：

1. 可访问且获准使用的执行入口。Docker 需 socket；SSH 需用户明确指定主机；NsJail 需实际可用的 chroot/setuid/seccomp 能力、固定二进制与私有根文件清单。系统可在任务目录构建这些用户态工具，不修改共享环境或宿主安全配置。
2. SSH 公钥校验与专用凭据引用，以及执行节点上的持久化暂存目录。框架使用显式 SSH 配置，不自动读取本机 SSH alias 或 ProxyJump。
3. 获准使用的 CPU、内存、GPU 设备和容量，allocation 计费规则或明确的自有零费用。
4. 对只读输入挂载、禁网执行、CPU/内存/PID/超时限制及有界输出回收的支持；挂载路径须在 daemon 所在节点可见。
5. 镜像准备方式、固定镜像身份与 GPU runtime 支持。

NsJail 配置使用 `endpoint=nsjail:///absolute/executable`、`nsjail_sha256`、`launcher_libraries`、`rootfs_path`、`rootfs_manifest_path`、`image_id`、`environment_id`、明确费用和现有 `limits`。根清单 `nsjail-rootfs/v1` 绑定 interpreter、python_home、每个普通文件的 SHA-256 与 executable 属性；不接受链接、设备、proc/sys 或预填任务目录。当前只支持已经安装并固定的 CPU Python 环境，准备工具可探测目标 tags、验证导入、发布既有环境回执；不支持 GPU、fork、任意 shell 安装或额外输出文件。不得把 CPU 测试写成 GPU 或科研实验验证。CI 的实际本地执行测试需显式设置 `EDARA_TEST_NSJAIL_CONFIG`，否则明确跳过；日常 fixture 不启动机器上的未授权环境。

若准备派发前长期占用 CPU，先在历史副本测量 `_check_plan` 等只读入口，不把这段时间算成模型等待。一次检查内使用已有读取缓存，随后释放；用关闭 profiler 后的耗时、返回内容哈希和零写入核对优化。某个资格检查加速不能表述为完整步骤已达到同等加速，真实 worker 的冻结源码也不会随开发目录变化自动更新。

接通后在已有授权和预算内确定有界 smoke 范围并保存验证证据。模型 profile 完整、网络可达或 GPU 可见均不能代替真实实验 Gate，也不自动恢复旧课题。需要新增资源或越过已授权范围时才向用户提出具体缺口。

## 当前状态统一的同run接入（P333-X91，历史交付边界）

恢复前读取execution/control/owner、当前确切Plan与有效Review、current_task等待、当前依赖原operation及topic/execution余额。历史focus理由和已替代任务只作来源；无关旧Idea失败不再阻塞当前Plan，但不能据此释放unknown或忽略未结算责任。合格Plan且准备已授权时由程序继续原准备任务，不购买新的“是否实施”Policy决定。对合格稿重新改科学定义，必须选择Review后已保存的新依据；单纯建议不能打断准备。

当前X90已按用户请求暂停于revision8，owner释放、监测已删除。Plan头仍为v9且rq:rq-3不合格；v7/v8旧pass、v9原partial、两份实现候选、原raw/失败/费用均保留。新投影只移除无关旧Idea的当前阻塞地位。若未来另获授权恢复该案例，仍需Designer处理v9当前核心问题及原要求解释加码，正常Review合格后才交接准备；这不是当前迁移任务的启动指令，不能回滚v8、修改v9投票或把历史解释静默当成已纠正。

X91交付当时只完成代码、固定响应/临时SQLite验收和只读接入预览，未执行apply/resume或模型请求，工作台当时仍为旧源码。2026-10-27已另获授权重新加载工作台并完成X95只读检查，案例仍暂停；实际记录见[交接§7–8](handoffs/evidence-dfs-batch-2026-10-27.md#7-用户授权的工作台重新加载与真实库只读检查2026-10-27)。旧接入预览不授予恢复权限。该变化不需要重写原库或增加一种恢复API，未发送作者使用v4，已冻结请求保持原schema和原消息。预览不是未来作者/Review精确报价，发送前仍冻结完整packet并由R2报价，预算不足按实际缺口停止。

## Plan原文本纠错与修订接入（P333-X89，历史适用范围）

先只读核对原operation、raw、processing、控制和topic/run/action预算。无歧义语法解释才是零费用恢复；多个字段归属均合法时，状态必须是需要作者纠正，不能凭经验补括号。现有correction_preview可显示captured_text来源、原纠错授权、剩余两个槽位、完整报价与余额缺口。该分支通过原消费者恢复，不调用仅限本地解释的output-recoveries接口，不新建reconciliation执行冒充同run恢复。

当前X88失败call-84c1a5e1275f9e5827ba687b有四个旧schema合格解释，应保留全部原文与失败，后续显式授权后由同一run的controls resume驱动原消费者做收费纠正。原Policy决定与作者原响应不重买，纠正调用另存原两个槽位；新版本仍独立Review。新局部修订契约仅用于后续未发送任务，当前已发送v2请求不能换成v3。技术等待、owner释放、原金额、无unknown等条件仍须临发送复核，预览不预留资金。

新Plan作者可局部替换字段或明确needs_policy；原样返回不生成新版本或重复Review。新准备完成需要实际环境、材料、实现和合成回执；设计Review通过不能代替它们。旧混合义务由Designer在新版本显式拆分，由同一次Review检查保留约束，程序不按关键词搬走旧门槛。新的requirement_results引用必须来自本次真实检查目录，缺失或跨Plan/实现的Effect证明不能被accepted文字覆盖。

本轮只做代码、固定HTTP/临时SQLite离线验收及原库只读接入预览。工作台仍加载旧进程代码，真实run保持waiting，监测已停止；没有apply、resume、真实模型、Docker或实验。结果与运行前条件见R5交接§30和current-capabilities-v1.json#plan_revision_validation。后续接入需重启空闲工作台并重新核对原预览、剩余额度和原槽位，不刷新预算。

## 同一准备任务接入与恢复（P333-X87，历史交付边界）

新task使用`preparation-task/v2`。先读任务业务状态及等待原因，再读execution控制、owner和原operation；旧子job的error/running不单独判定新失败。已有同Plan任务时继续该任务，输出阻塞不购买“再次实施”的Policy决定。外部资源、Designer细化、Review、技术处理、unknown分别展示；用户只提供API、算力和访问权限。

复用下文同一`technical-recovery-preview`与`technical-recovery`入口。X83只处理发送前客户端故障；X87还支持paused/waiting task的原候选接入，不能把“已有作者operation”一概当作拒绝条件。预览验证原决定、已结算响应、确切科学绑定、当前控制、已释放owner和零在途/unknown，列出各候选原始来源、语法解释、未通过的契约以及待Designer处理的分析提议。科学变更不直接发布，额外字段不静默删除。

apply必须匹配preview_id、control revision和幂等键，仅追加恢复回执并保持paused；不刷新余额、不改父链、不重买原决定。resume之后消费原raw，将不同operation的文件保存为不同未验收候选，后续Designer/Review/实现验证仍正常执行。普通代码修复可由Designer明确保留原Plan，不自动制造新版本；科学修改仍要求新Plan独立Review。草稿版本冲突应重新读取，禁止覆盖别的任务或自动拼接同名候选。

X87交付只做离线验收及原库只读预览，未apply、未resume。预览和请求草案在原运行根`preparation-simplification-x87`，权威结果见`current-capabilities-v1.json#preparation_simplification_validation`和R5交接§28。源代码已变化不表示现有工作台已加载新代码；后续获授权接入前应重启空闲工作台并重验预览。原停止/暂停、unknown、预算不足和科学Gate语义不变。

## 资源登记与自主准备（P333-X77）

工作台新增独立“资源”入口。未建课题也可登记模型API、SSH/GPU计算配置和公开数据/Git来源；仍复用模型/执行ProfileStore。来源可以尚无hash，登记不代表下载、授权或已验证；凭据使用引用。旧角色配置可显式导入目录，不能自动成为实验被试授权。

准备入口使用`scope=preparation`与确切eligible Plan。只读预览为`POST /api/runs/{run_id}/preparation-authorizations/preview`或`edara-policy preparation-authorization-preview --workspace <workspace> --mandate-version <id> --plan-version <id>`。正式授权仍走原experiment-authorizations；准备执行使用新的execution和显式准备配置，不恢复已完成Plan-only。

执行配置的`authorization_scope=preparation`硬性禁止subject和正式experiment。`preparation.schema_version=experiment-preparation/v1`声明公开获取与单项/累计流量、存储、超时及有界恢复额度。原模型费用继续经R2计价，SSH计算必须提供整个allocation每小时价格或明确自有零价；价格未知不能假定免费。准备任务可做设备检查、安装检查、合成smoke和独立实现验证，完成后停止并输出真实实验的保守完整动作包络。

资源缺口显示最低能力、数量、用途、候选、费用估计和替代方向。`POST /api/runs/{run_id}/research-requests/{request_id}/resources`选择已保存配置并带原控制/资源revision，执行“补充并继续”；原回复和绑定保留。只部分满足时继续等待，需GPU探测时先进入原预算下的验证，成功才继续业务。普通答复或自报`resources_provided`不能代替绑定及实际匹配。“选择调整方案”保存结构化决定，由原Policy/Designer创建新版本并独立评审，不改原Plan。

P333-X85替代“准备中所有设计细化必须先由用户选择调整方案”的旧限制。新准备启动默认冻结`preparation.responsibility_policy=system-preparation/v1`；旧启动幂等重放保留原字段，普通resume不迁移配置。新界面创建的准备配置明确带该策略；已有配置/已冻结请求不静默升级。已授权方向内的参数、场景、提示词和统计约定交给Designer；Implementation生成材料、构建环境和合成结果。只有真实API/计算主机/凭据缺口经目录匹配后发给用户，Policy的自由文本提问不能绕过该资源验证。额度不足继续由R2报告，不自动增资。

旧待办接入先运行`edara-policy preparation-policy-preview --workspace <workspace> --execution-id <id> --request-id <id>`；对应HTTP为execution下GET `preparation-policy-preview?request_id=...`。正式`preparation-policy-adopt`还要求expected-preview-id、expected-control-revision、idempotency-key及reason；HTTP为POST `preparation-policy`。事务复验原作者响应、未回答请求、当前Plan/mandate、控制和余额，只追加转交系统重新分类的记录，绝不写resources_provided=true或替模型补科研理由。应用后保持paused，实际新步骤和模型调用等待另行resume授权。

全局目录`GET /api/resource-inventory`不打开研究库；课题目录`GET /api/runs/{run_id}/resource-inventory`可带execution_id。已登记目录、授权资源、取得的内容和验证回执分别展示。不要把文件数量、构建成功、工具返回文本或阶段ready当作科学结论。

准备故障处理：公开GET确认暂时失败按冻结max_attempts有界恢复；依赖/实现问题按max_corrections有界新修订；unknown先观察原operation。操作身份、旧raw、失败与费用不因重启、资源补充或改名刷新。冻结步骤packet后优先消费原响应，再复用已完成的下载/构建。阶段完成以后仍需新的明确实验授权，且发送/提交前检查版本、依赖、控制、完整报价和剩余额度。

Policy实验委派的live客户端必须绑定当前动作服务的同一SQLite连接。运行时原客户端可持有同库另一连接，委派只创建动作局部客户端，保留冻结profile、phase和预算，不改写共享客户端；不同数据库直接拒绝。ExperimentService仍核对客户端类型、连接对象、冻结角色配置、原R2回执及控制/预算，不以路径相同替代服务内绑定检查。

历史Policy菜单按原请求的冻结schema回放。P333-X115把既有已交付schema恢复从单一preparation协议推广到所有已冻结OutputContract的Policy请求：先验证原包生成的完整输出schema与保存的合同一致，再恢复同一Offer的原schema；整个菜单、引用、观察和repair输入仍需完全相等。没有OutputContract的历史QuestionTask仍只接受完整匹配的两种旧schema（无requirements、或无条件的requirements）。新请求使用当前schema；旧请求不能借恢复获得新字段权限。organize_evidence的problem_refs现在与其他ReadTask共用引用目录和字段诊断，错误引用只能通过原合同已授权的有界policy_task纠正，offer_id保持锁定。原失败、响应和费用保留；恢复后仍执行正常行动审计和科学Gate。原检索与处置须重新核对实际回执，不能把schema兼容直接当作完成证明。

恢复预览必须区分paused/waiting与failed终态。普通RuntimeService.control和execution_scope仍拒绝failed执行直接resume；不得手工改jobs状态、清除失败或暗中新建执行。P333-X83 的 `policy-technical-recovery/v1` 处理原 Policy 决定已捕获并结算、preparation 本地客户端绑定失败且尚无 action operation/提交的情况；X127 复用同一协议处理上文精确核验的来源获取失败。它不开放通用失败重试。

只读入口：`edara-policy technical-recovery-preview --workspace <workspace> --execution-id <id>`，或GET `/api/runs/{run_id}/executions/{execution_id}/technical-recovery-preview`。显式应用：`edara-policy technical-recover --workspace <workspace> --execution-id <id> --expected-preview-id <hash> --expected-control-revision <revision> --idempotency-key <key> --reason <reason>`，或POST同execution下的`technical-recovery`，body为同名下划线字段及actor。应用在事务内重验完整预览；失效preview、科学/配置变化、未释放owner、用户stop、未授权unknown/在途均阻断。preparation 分支仍拒绝已有作者 operation；来源恢复仅复用已完成操作，历史费用保留权限须通过原 retained-liability 校验。只读预览与应用均不启动worker。

恢复复用原execution_commands与控制事件，追加不可变回执保存root/Policy/step/子job的原失败状态、错误、结果和时间，以及原响应hash、科学绑定和预算。应用仅把同一root置paused、原step置technical_recovery_ready、原失败子job置blocked；不改config、scope/grant、operation、raw、处理回执、科学版本或处置。随后仍需单独显式resume。恢复期间丢回执、原决定/packet/科学绑定变化会阻断，不转为重新购买Policy决定；重复apply只返回原回执，不能覆盖后来用户pause/stop。

research_plan 在已完成步骤和下一次观察之间发生本地故障时，同一入口提供 `completed_step_handoff`。必须仍是原活动轮次、终点为 `plan_reviewed`，无 owner、在途或活动子任务，未决责任全部已核验且预算充足。恢复回执保存原失败和已完成步骤；apply 只把 root 置 paused，完成步骤与原审核不重跑，resume 后重新观察。不能借此重发未知操作、执行实验或刷新恢复次数。预览后预算、控制或已完成步骤变化，必须重新预览。

显式追加预算使用现有 `RuntimeService.grant`／`POST /budget/grants`：Topic grant 增加总授权，run grant 只增加当前子额度；需同时扩大两层时在同一事务内分别追加，二者代表同一可用资金边界，不能相加当作双倍总预算。保留费用的旧恢复授权按原基线与后续 grant 回执核验，不改冻结配置，不重新开账，也不释放已发生费用或未知占用。用户没有追加授权时不得自动 grant；静态批次分配仍受原限制。

本次代码验收仅mock HTTP/Git/包索引/SSH/Backend和临时SQLite，并在已安装Edge中验证本地界面。未使用真实科研模型、GPU、Docker或公开下载。实际远程主机、凭据、数据许可、驱动和端点能力仍须在后续获授权的准备运行中验证；未测试的基础设施不标已可用。

## 执行准备与 Bridge 恢复（P333-X76）

执行规格草案、合成算术dry-run及条件报价均不授予执行权限，不修改已完成Plan或旧run。模型角色配置只可作为报价参考；实验subject须显式绑定不可变配置，不能把两个同模型别名当作不同身份。报价保留原capacity policy，不默默降低输出上限。完整报价未知时列出已知部分、未知变量与课题余额，不能把旧run剩余额度当作新授权或额外资金。

Bridge新槽位由R2先prepare后claim；已有槽位使用冻结请求/报价与原raw。未被 X125 精确纯模型权限覆盖的 unknown 仍阻断重发。暂停后恢复在同一授权上下文消费原回执，提交前再核对控制、依赖；旧失败不清除。普通JSON对象传输不替代实现的科学字段校验，subject调用不增加隐式付费修正。

X76已离线验证首次登记、暂停/原raw恢复、重复消费和预算边界。真实Plan仍有compute前置证明、条件及多模型多轮展开、资源隔离和实际环境验证待办；在这些项及独立授权完成前，不调用被试模型、不启动Docker。旧Plan-only保持completed。

## 暂停后的读取性能优化（P333-X75）

先通过现有Policy/R2 pause发出控制，保留已发送在途请求及费用，等待worker释放再改源码。本次暂停前的一份Plan修订响应call-d077953715a3ddab16a34c50已保存并结算15,749 microUSD；没有在优化期间启动新模型请求。监测plan-only-x74-5已删除。

只读性能比较使用同一暂停数据库、独立前后Python进程、固定PYTHONHASHSEED=0，双方开启cProfile。当前完整观察255.60→42.04秒、SQL33912→4406；单Plan资格15.97→4.79秒。两种输出hash一致，原库hash未变。这不是已实测的live总耗时提升；未恢复run。初次未固定hash seed时仅原有证据列表集合迭代顺序不同，之后固定环境逐字节验证，没有改写排序契约掩盖差异。

读取复用不替代发送/发布时的版本、控制、预算、unknown检查。后续若授权续跑，应先检查暂停期间保存的原修订响应及对应job，不购买替代响应。此优化不修复独立的实验Bridge首次operation登记缺口，也不启用实验。


## Plan原响应恢复与执行绑定（P333-X74）

继续使用output-recovery-preview/output-recover及工作台operation恢复入口。原Plan-only作者若因旧模型节点执行绑定校验失败，预览返回recovery_kind=plan_design、scientific_content_equal=true、model_calls_required_for_recovery=0、publication_allowed=false。仅预览不写库；应用必须是绑定原operation/request hash/raw ID的正式operation_reconciliation。追加处理解释保留原错误，不能在原v1契约中补写author_draft权限。已有处理回执幂等重放，原run是否续接仍单独遵守用户授权、版本、预算和控制。

新Plan作者的提示词/schema明确可省略未绑定的实验profile和调用上限，不能猜测。遗漏原任务要求的内容可进入原任务内最多两次纠正，完整复验后才保存草稿并单人Review；审计或Reviewer判断不因此可以改写。原已付作者或Policy响应不重新购买。

执行配置新增experiment_node_bindings={plan_version_id,nodes:{node_id:{profile_version,max_calls}}}，字段仅引用该配置显式选择的不可变实验模型版本。执行预览使用所选冻结execution profile，改变配置需要重新预览。绑定缺失、未知模型、错误Plan/节点、正数上限不足或预算不足时仍阻断发送；不能用写Plan的作者模型填作被试模型。未来执行还需其余既定实现、资源、授权和Bridge条件，本次不启用这些操作。


## Plan-only 授权与预览（P333-X73）

`policy plan-authorization-preview --workspace <existing> --mandate-version <current> --proposal-version <exact>` 通过mode=ro/query_only读取；HTTP同源入口为 `POST /api/runs/{run_id}/experiment-authorizations/preview`。返回缩小后的动作/制品范围、原检索复用关系、单评策略切换、R2余额和阻塞。预览不建立run、job、模型请求或资源授权。

正式应用沿用experiment-authorizations接口，明确 `scope="plan"`、`expected_proposal_version` 和 `expected_mandate_version`；人工本地experiment_authorize命令零费用应用mandate及Review策略。幂等重放不重复应用，版本变化重新预览；自身本地授权命令不阻塞静默边界，但其他运行或在途操作仍阻塞。既有完成run不resume，Plan调用使用后续新execution；新子额度不刷新课题余额。

正常路径为Policy委派Plan→作者保存→程序单人Review→Policy计划报告，无自动仲裁和中间行动审计。精确调用前仍做R2报价；完整Review材料由系统构造。Review pending/unknown优先原回执，控制或预算不足保留待审状态，不反复写作。plan_reviewed表示合格计划评审完成，UI明确实施/实验尚未授权。旧未注明scope的授权请求仍按原完整实验接口回放；工作台新授权按钮显式提交plan范围。


## 分组检索处置（P333-X72）

观察中的disposition_coverage显示要求、已接受和剩余查询数；query_groups描述实际批次/来源返回状态，包含成员引用、少量元数据样例和省略范围。查询清单与组引用不被材料分页静默截掉，论文正文和完整结果仍通过既有目录/inspect读取。

模型明确提供search_refs（查询或组短键）、outcome、reason及必要source_refs，一段共同理由可以覆盖多个明确选择的组。程序不建议某组“无用”，不填理由，不提供会随新查询变化的all通配符。deferred表示保留待后续处理，已提取、已准入或本次未引用的材料也可被保留；不能由该状态推断未读、无用或全文已读。来源失败/unknown不能冒充零命中；检索处置完成只代表工作流已说明结果去向。

新观察 `source-reading/v1` 分开显示目录元数据样例、提取章节数、准入证据数、确切作者可用材料和目标正文显式引用。计数在分页前按真实来源映射汇总，同论文多个命中不重复计章节；最多六个已处理来源样例可通过既有 inspect 展开。没有记录时保持未知，不能以 inherited evidence 推定本稿引用，也不能替 Policy 补未采用理由。历史报告发现事实表述冲突时，保留原结论，在验证报告/终态导出追加事实勘误，更新导出哈希并备份旧文件，不为报告勘误购买模型调用或改写研究库。

少覆盖或来源引用不符在新契约编译时反馈确切缺失短键；已有两次有界Policy纠正和R2预算/控制不变。正常交付缺处置可以在保留旧拒绝的基础上补充新报告，不需额外行动审计，不等于重复执行旧不完整报告。历史原输出仍使用原冻结包，不把旧search_ref自动扩成一组。

历史X72启动前：40条查询在原step37中全部可见，按批次/来源状态形成8组（6、8、8、7、2、1、1、7条），原3条说明未发布、accepted为0/40。后续真实X72已由新的Policy原响应完成40/40处置及proposal_reviewed；第8组阅读表述另追加零费用事实勘误。当前状态见现有交接和导出，不沿用启动前待办。


## 正常交付字段与原回执续接（P333-X71）

proposal_reviewed/design_ready 必须有明确科学范围，但 alternatives 可以省略或为空；inconclusive/direction_abandoned 保留替代行动要求。技术、资金、资源与用户控制事实不需要模型编造替代方案。此区分不改变1/1/3评审策略、R1资格、调用控制或检索处置规则。

如果原响应已通过JSON/schema，只因旧消费者额外要求alternatives而失败，不修改原JSON，不购买纠正、决策或审计。用既有只读输出预览核验原raw/request和Offer，再由原消费者按新规则重放。正式续接前仍检查当前版本、控制与预算；没有必要创建新的语法恢复解释。

本次step37原回执编译通过，但40个有效检索仅有3个处置说明，剩余37个仍是独立待办。预览必须分别说明“字段校验可恢复”和“尚不可正式交付”；不得复制已有理由、伪造未读来源判断或把查询返回直接判为处置完成。当前交付不apply、不resume。


## 自动作者后评审（P333-X69）

新轻量执行冻结 `author_review_routing=author-review/v1`。已有执行保留原配置，通过既有研究策略命令在安全边界显式接入：

```powershell
edara-policy review-policy-preview --workspace <workspace> --policy-version research-stage/light-v1 --author-review-routing author-review/v1
edara-policy review-policy-apply --workspace <workspace> --preview-file <saved-preview.json> --idempotency-key <stable-key>
```

preview 为只读；apply 为零费用本地命令，不恢复原执行、不发送模型请求、不追加预算。原 paused/stop 仍有效；重新开跑须有用户授权并使用正式控制入口。当前交付只生成预览，未在真实库 apply。

程序安排 Review 有独立步骤和路由回执，不伪造模型决定。接入前已付但未派发的旧作者决定保留；仅确认 action 子树无发送/raw/提交后，才追加 `author_review_required` 处置并标旧步骤不再执行，原因是调度变化而非科研材料变化。已有操作始终先恢复，unknown 不替换。保存后中断和评审已提交丢回执由既有命令重建衔接。

工作台区分待评审、无变化、核心阻断和未解决建议；恢复/无变化不代表科学通过。定向离线证据见 `current-capabilities-v1.json#author_review_validation`。


## 说明字段与分页输入（P333-X68）

新选择使用 offer-input/v3；旧已发送请求不改 schema。候选说明可通过原 `output-recovery-preview` 只读检查，ready 且 `correction.status=local_recovery_available` 表示可以零费用追加解释，不需要购买纠正。仍用 `output-recover` 绑定原 operation/request hash/raw ID，并由原 Policy consumer 续接；恢复不直接 promotion、不生成新的审计或科学意见。

原路径和值保存在 `metadata.explanatory_annotations`，候选关联保持原作用域。实际执行字段仍走 schema、引用、版本及资格检查；未能解释的非说明内容保持阻塞，不静默删除。已有付费纠正优先消费，额度和费用不刷新。

Policy 新请求只投递一个活动目录页及当前任务；需要更多来源、章节或历史时使用明确游标的 inspect。目录分页、JSON字节缩减均不等于科学覆盖或真实token下降。旧packet-v1仍可重放，不需要因换投影重买原决策。

本轮交付停在真实run之前，恢复仅作原库只读预览和隔离副本验证；具体operation及预算见交接最新条目。


## 轻量审核接入（P333-X67）

新策略 Idea/Method 单评、Proposal 三评，只有开题与提前结束整个研究额外行动审计。`proposal_reviewed` 是流程完成，设计资格与实验验证另列；不要求先消除全部建议。旧请求继续按原协议恢复，换策略不重买已有审计或 Reviewer。

先通过原 `output-recovery-preview` 检查保存响应；需要应用时仍用原 `output-recover`。策略接入命令为：

```text
edara-policy review-recover --workspace <workspace> --bundle <old-bundle> --expected-binding-fingerprint <original-binding> --idempotency-key <stable-recovery-key>
edara-policy review-policy-preview --workspace <workspace> --policy-version research-stage/light-v1
edara-policy review-policy-apply --workspace <workspace> --preview-file <saved-preview.json> --idempotency-key <stable-key>
```

已有 Reviewer 原 raw 经 `output-recover` 解释后，`review-recover` 以零预算消费原槽位；它不补买剩余评审，也不把旧三人 bundle 标完成。然后重新生成策略 preview。preview 使用只读连接，不建表、不发模型；apply 是显式零费用本地命令，重查安全边界、契约、head、选择和原评审事实。保留旧 bundle、要求、失败、费用；建议不等于已经满足。切换策略不会自动恢复执行，不改变旧 frozen model profile，不追加预算。新同库续跑前仍核对执行状态、余额和回执。

补充检索要求继续生效。Policy 必须说明选用或未选用结果的理由；程序验证真实响应、查询和来源引用，未记录处置时仍为待办，不把检索当正文阅读或科学覆盖。轻策略处置不要求独立审计，界面明确其来源。

本次交付止于离线验证及同库只读准备；本节命令不是对真实研究库已经执行的记录。后文 X49–X65 的策略描述用于相应冻结协议，轻量策略以本节与 ARCHITECTURE §1.1.1 为准。


> 当前为 `P333-X49` 的离线契约修复，源码未提交。当前检查与前序失败见 `current-capabilities-v1.json#offer_contract_validation`；旧 R1–R5 和 live 记录仅绑定各自源码。本轮保留五个真实研究库，不续跑、不迁移、不追加预算。路线见 [plan](plan.md) §0；契约见 [ARCHITECTURE](ARCHITECTURE.md)。

## 1. 当前状态

- 真实 run `4ee7e52b4ead42db8059459cb82c0a3c` 为 `paused=true`、`stopped=false`，P0 归档；无在途请求、owner 锁释放（以 pilot/交接为准）。
- 运行源码 M3 `a5340ca…`；M4 `bed62bdc…` 在 maintenance-04 安装/离线验证，**未激活**。
- 旧 run、旧响应、旧失败、旧费用、旧 unknown 只读；不迁移、不改写。
- R1 使用当前 `research.db`、jobs/calls/decisions/events；真实 workspace 的 schema 与旧审核不因只读检查而迁移。旧 accepted 缺 R1 绑定时是 `legacy_unbound`。
- 新 live 调用需要明确授权、固定 profile 与预算；P1a 历史切片的 $0.4 上限不是所有阶段的通用额度。资金由 R2 的 topic/run/action 额度管理；R3 科学工作授权不替代资金授权。
- 用户修改 `docs/GROUP-MEETING-2026-10-19.md` 不覆盖、不提交。

## 2. 安全边界

| 边界 | 规则 |
|---|---|
| 真实调用 | 只有显式授权才发起；P0 不发付费请求 |
| 预算 | 整数微美元；reserve/settle/unknown；不刷新、不重设 |
| unknown | 保留 hold；纯模型且有关闭证明时按 X125 继续原 attempt 额度；其他 unknown 仅按证据对账 |
| not_sent | 只有账本证明 HTTP 前失败时，同 operation 有界重试 |
| 阶段资格 | 只由精确绑定的独立 Review 产生；`eligible` 不等于科学证明或执行许可 |
| 来源 | exact quote/span/hash；不伪造/不猜来源 |
| 旧 run | 只读；不改写响应/失败/费用/checkpoint |
| 冻结包 | 不热改；旧 run 用自身冻结包 |
| 凭据 | 只从环境变量读取；不写入仓库/日志 |
| 网络 | 无隐藏网络；搜索/获取显式记录 |
| 文件 | 不覆盖用户文件/未跟踪改动；不提交真实 run/PDF/密钥 |

## 3. P0 操作

### 3.1 归档 phase4 的只读核对

使用冻结解释器/observer，或 `mode=ro` + `PRAGMA query_only=ON` 的 SQLite 只读查询。不要复制真实 DB 绕过权限，不要用开发树 resume。

核对项：

- `decisions` 8；
- `science_artifacts` 0；`science_reviews` 0；
- `proposal_artifacts` 1（`problem_anchor`）；
- `science_reads` 1,304；
- model operations 284 / summary operations 202；
- spent 3,555,788 / held 477,771 微美元；
- run `source_version=a5340ca…`。

### 3.2 文档维护

- 三份主文档：[plan](plan.md)、[CONTEXT](CONTEXT.md)、[TASKS](TASKS.md)。
- 每阶段开始/结束更新；每个决策追加 ADR；每个任务勾选并写证据。
- 历史文档/ manifest 只追加索引，见 [history/README.md](history/README.md)。
- 旧 test-catalog 和 Registry 历史结果只对应原源码；R1 登记为 `P333-X44`，实际检查与其源码绑定，不能沿用旧通过数。

### 3.3 提交

- 小步本地提交；不 push/merge，除非用户明确授权。
- 只 `git add` 本次文档/代码；不把用户修改、真实 run、PDF、密钥、缓存加入。
- 提交前 `git diff --check`、JSON/链接检查；提交后记录 hash 到 handoff。

## 4. 运行入口与 R1 接口

下面 P1/P2/P3 等独立命令是显式阶段批次。R3 自主 Policy 使用具体科研动作，不把启动整个阶段批次等同于一次科学决策。

```text
edara-p1a run --workspace <dir> --paper <path> --title <title> --mode fake
edara-p1a run --workspace <dir> --paper <path> --mode live --model-config <fixed-profile.json> \
  --parser-config <parser.json> --budget-microusd 400000
edara-p1a status --workspace <dir>
edara-p1a export --workspace <dir>

edara-p1b run --workspace <p1a-workspace> --mode live --search arxiv   --gap-model-config <fixed.json> --idea-model-config <fixed.json> --critic-model-config <fixed.json>   --budget-microusd 600000
edara-p1b status --workspace <p1a-workspace>
edara-p1b export --workspace <p1a-workspace>
edara-p1b rollback --workspace <p1a-workspace> --statepoint <id>

edara-p2 run --workspace <p2-workspace> --manifest <papers.json> --mode live ... <下述完整阶段审核参数>
edara-p2 status / export / rollback / stale

edara-p3 run --workspace <p2-workspace> --mode live --editor-model-config <fixed-editor.json> ... <下述完整阶段审核参数>
edara-p3 status / export / show / review / tree / ledger / claims / sources

edara-p4a run --workspace <p3-workspace> --mode live \
  --judge-model-config <fixed-glm.json> --budget-microusd 1000000
edara-p4a status / recompute / report / rubrics

edara-p4b run --workspace <p3-workspace> --mode live \
  --generator-model-config <fixed-deepseek.json> \
  --judge-model-config <fixed-glm.json> --budget-microusd 1000000 --repeats 3
edara-p4b status / recompute / report

edara-bench inspect --case <ai-idea-bench-case.json>
edara-bench list --root <case-dir>
edara-bench materialize --case <case.json> --pdf-root <papers> --output <row-workspace>
edara-bench papers --row <row-workspace>/row.json
edara-bench run-row --row <row-workspace>/row.json --workspace <pipeline-workspace> --mode live \
  --topic-contract <topic-contract.json> --parser-config <parser.json> \
  --model-config <generator.json> --critic-config <baseline-judge.json> ... <下述完整阶段审核参数>

edara-ui --workspace <workspace> [--workspace ...] --host 127.0.0.1 --port 8765
```

### 4.1 阶段审核配置

P2/P3/Policy/UI/flow/bench 复用 `policy.runtime.build_reviewers`。live 审核必须在相应命令上提供全部参数，生成器/解析器等参数仍按各命令配置：

```text
--review-model-config <reviewer-1.json>
--review-model-config <reviewer-2.json>
--review-model-config <reviewer-3.json>
--review-arbiter-model-config <arbiter.json>
```

三个 reviewer 独立接收同一冻结 packet；不保证来自三个模型家族。缺配置或无效配置明确失败；不能回退旧单 Reviewer 或 fake。旧 alignment 配置键仅作为显式迁移输入，与新配置同时出现且不一致时拒绝。UI 加载配置本身不发起审核，review POST 必须明确 `mode`；live 必须给正预算，fake 不得给真实 workspace 生成资格。

原始 row 的 `edara-flow full` / `edara-bench run-row` 还需显式 `--topic-contract <json>`，保留给定的 RQ、scope、阶段必答集合及用户约束；系统不从简短 row 文本猜研究问题。仅 fake 入口可使用标明用途的 fixture contract。提供旧契约材料也不会导入旧 Review 资格。

### 4.2 研究 API

前缀为 `/api/runs/{run_id}`。下面 GET 全部只读，旧 schema 不执行初始化；新状态快照来自同一个 DB 事务，不拼接磁盘导出文件。

| 方法/路径 | 契约 |
|---|---|
| GET `/research-state` | TopicContract、版本 heads、当前选择、阶段资格、snapshot token；旧状态为 `legacy_unbound` |
| GET `/artifacts/{artifact_id}/versions` | 不可变版本及依赖历史 |
| GET `/reviews/{bundle_id}`、`/eligibility?version_id=...` | 原票/仲裁/绑定与统一资格结果 |
| GET `/jobs/{job_id}` | 已持久化的运行状态与失败 |
| POST `/artifacts/{artifact_id}/versions` | 必需 `expected_head`（仅首次可 null）、TopicContract version、幂等键、原因和 execution context |
| POST `/reviews` | 精确 version/head/contract、幂等键、mode/预算；先持久 queued job，再由独立线程连接执行 |
| POST `/promotions` | 精确候选 head、contract、selection revision、qualifying bundle/fingerprint、幂等键及原因 |

同步版本/promotion 成功返回 200；异步审核返回 202 和 bundle/job ID。过期快照、路径冲突或幂等键冲突返回 409；缺字段、配置或业务资格不满足返回 422。原请求重放返回原回执，不追加科学机会；刷新后应明确提交新命令。只读查询、按钮显示和人工注释不授予 promotion 资格。

HTTP 写命令只接受 human 来源，并由服务建立自己的 job；不得通过请求体冒用 Policy run/step、既有 job 或 decision。CLI/Policy 的内部服务调用保留其真实执行上下文。

约束：

- `--mode fake` 使用 fixture，不得当科学结果；
- 新通用 live profile 使用 `capacity_policy=max_available/v2`（`P333-X57`），不要求专用 tokenizer；按有来源的输入计费上限和 topic/run/action 最小可用额度冻结输出与预留，不能同时填写固定 `parameters.max_tokens`。历史固定容量和 `max_available/v1` profile 与已发送请求保留原语义；
- fake 审核不能给真实 workspace 产生 live 资格；模型配置、mode 与实际调用回执必须一致；
- 归档 run 保持只读。继续使用历史材料时应显式创建新版本并重审，不能把旧 accepted 直接迁移为 R1 资格。

## 5. R2 调用、控制与恢复

每个新入口持久化 execution root job 后才运行。课题总预算约束全部入口，run/action 子额度不会提供额外资金。首次开账列出历史 settled、held 与新增授权；历史未归属调用仍计费，不补造来源。控制请求返回 accepted 与独立 effective state，HTTP 202 不表示已经暂停或科学通过。新增预算不自动 resume；stopped execution 不能恢复，继续研究创建新 execution 并保留原调用来源。

`max_available/v2` 复用现有容量规划器与 R2 账本，删除字节估算的上下文硬拦截。当前没有安装可靠计数器，`context_preflight.status=unverified`、`input_tokens=null`，wire 字节数只作诊断。新策略显式将有来源和日期的 `context_window` 作为声明的输入计费上限：按完整窗口输入费用加本次输出上限报价，不把窗口减输出或历史平均倍率冒充实际输入；不提前享受缓存折扣。输出仍取端点最大能力和余额允许的最大值，且不能超过窗口减配置余量。`input_bound` 在此策略中是预算上界，不是实际 token 数，不参与输入超窗判定。

能力必须有 endpoint 依据，或已有明确授权的 upstream 依据；后者在回执中如实保留，不能标成端点实测。价格须有日期、HTTPS 来源及已验证 USD 依据；思考输出须包含在输出计费上限内，或请求已明确关闭思考。配置的计费上界和价格仍是提供方能力声明，无法确认这些前提时不能发送。缺余额返回 `budget_exhausted`，不能截断必需材料来凑预留。完整响应按真实 usage 结算；费用超过预留继续触发原 R2 异常处理。

提供方明确返回超窗时记录 `model_context_exceeded`，保留完整 raw 与诊断，作为技术容量问题处理，不成为科学否决。无可核验 usage 时保留 `billing_unknown` 和原 hold，不能推断费用为零。原请求重放只返回原错误或处理回执，不自动重发；后续需调整读取范围、分页或任务边界并重新绑定输入，不静默删掉必答 RQ 或审核必需材料。发送后超时仍是 `outcome_unknown`，不按超窗处理。

历史 `max_available/v1` 和固定请求继续使用其冻结的 wire 字节算法，完整校验旧 fingerprint、quote 和预算快照。新策略必须通过新 profile/执行配置显式启用，不修改旧 operation；已有 raw 优先本地处理，已成功提交按原回执复用，不因新余额或配置重算、更换请求或重发 unknown。

R2 新冻结策略允许 HTTP 前连接失败最多 3 次总 attempt（含首次），间隔 5/30 秒，重试前重新检查预算。缺明确策略或传输证明的旧操作不能自动获得该权限。普通 429/5xx、发送后超时和取消不是未发送证明。

| 情况 | 行为 | 禁止 |
|---|---|---|
| not_sent + 原策略 + HTTP 前连接失败证明 | 同 operation 有界重试，每次重新原子预留 | 重置计数、换 ID 逃逸 |
| outcome_unknown | 保留 hold；仅受 X125 权限约束且传输已关闭的纯模型可继续原 attempt，其他仍阻塞 | 超时释放预留、无策略的 resume 或换 run 重发 |
| billing_unknown | 保留 raw 与 hold；独立检查响应和审核有效性 | 把未确定费用当零，或把费用未知等同科学否决 |
| 完整 raw 已保存 | 本地重放计量、解析、幂等消费 | 为恢复同一结果再次调用模型 |
| 格式/字段错 | 保留失败；仅确定性本地结构恢复，作者付费修复另记 child operation | 补造 reviewer 内容或重抽科学意见 |
| 引用未读/越界 | 拒绝该对象，保留其他；修订需新科学版本 | 回滚或改写旧证据 |
| 科学不足 | revision/evidence job | 自动接受/重复提交刷机会 |
| 预算不足 | 暂停，保留 partial | 部分接受 |
| 崩溃/并发 | 本机锁、owner epoch、独立心跳、精确回执恢复 | 制品计数推断成功，旧 worker 继续发布 |
| 旧 run | 只读 legacy 适配器 | 热改冻结包 |
| Reviewer 不可用/冲突 | artifact 停 submitted；报告原因 | 作者自评/数量提升 |

跨 run 续接记录原 operation/job 与新执行授权。完整结果按原绑定复用，raw 仅本地消费；确认未发送也必须满足原策略和累计次数。原 run 保持 stopped，旧费用与 hold 不转移。回退先 preview，再带科学版本与控制状态 CAS apply；只追加撤销/切回选择或恢复为新版本。历史 status-only statepoint 无恢复资格，rollback 不删除费用、响应、失败或审核，不自动开始运行。

### 5.1 执行 API 与命令恢复

以下路径均接在 `/api/runs/{run_id}` 后；这里的 `run_id` 仍是工作区入口标识，执行身份另用 `execution_id`。

| 路径 | 行为 |
|---|---|
| GET `/research-state`、`/execution-state` | 只读研究/执行摘要；科学 snapshot、control revision、budget revision 分开 |
| POST `/executions` | `{kind: policy 或 research_review, parameters: 对应原命令参数}`；先持久接收，再派 worker |
| GET `/executions`、`/executions/{execution_id}` | 队列、job、请求与实际控制状态、worker 心跳、费用和阻塞原因 |
| POST `/executions/{execution_id}/controls` | pause/resume/stop，必须提供 expected_control_revision、幂等键和原因 |
| GET `/budget`；POST `/budget/open`、`/budget/grants` | 课题或指定 scope 的整数微美元额度；首次开账与后续 grant 分开 |
| GET `/operations`、`/operations/{operation_id}` | 实际请求、逐 attempt、raw、结算和处理事实 |
| POST `/operations/{operation_id}/reconciliations` | 绑定 expected_request_hash；仅支持 `evidence={kind: saved_raw, raw_id: ...}` 的本地复核 |
| POST `/rollbacks/preview`、`/rollbacks` | 只读预览及带 CAS 的选择回退；旧 statepoint 不升级恢复资格 |
| POST `/versions/restore/preview`、`/versions/restore` | 只读冻结 source/head/契约/依赖与影响；apply 提供 preview、幂等键和人工 context，恢复为新修订，不自动取得旧审核资格 |
| POST `/reviews/{bundle_id}/recover` | 原审核槽位追加恢复事实；不改旧票、不另计一票 |

HTTP 用户不能提供内部 job/Policy/execution 身份。控制返回 202 仅说明请求已记录；版本冲突为 409，结构、引用或条件不满足为 422。恢复前先核验真实 worker 能力；无 HTTP handler 的独立 stage 明确标为 CLI 恢复，不显示可用的 HTTP 恢复按钮。独立 run 使用 `--execution-id` 续接原执行，读取冻结配置并拒绝显式参数或输入文件变化；终态 stopped 不允许续接。

本地人工版本编辑和选择命令使用单独的零费用执行身份，可以在模型工作期间通过 R1 CAS 保存；它们没有 provider 派发权限。回退仍要求相关研究链到达安全边界。

目前没有外部账单真实性验证器或自动账单抓取。缺 usage 的 hold 不能凭 HTTP 提交金额释放；相应未知费用保留。GET 不初始化 schema、不修改状态、不触发模型调用；读取错误不能冒充空数据。

### 5.2 R2 离线验收

最终 `python tools/test_runner.py run -- tests/framework -q` 为 **436 passed / 294.21s**，211 个源码/测试/配置文件的摘要在运行前后均为 `875604151c55046d3ba36a184ef3303ca7a8918fb95f01fa9f17e0c6bdf18e73`。首轮完整回归为 **421 passed / 2 failed**；修正 P1a 旧式返回断言，并补齐子 job/Policy step 中断投影、受管审核槽位尚未创建调用时的恢复，再完成最终回归。前序定向失败和范围保存在 `evaluation/manifests/current-capabilities-v1.json#r2_validation`，不叙述为一次无失败验收。

验证覆盖真实 SQLite 事务与连接竞争、mock transport 故障点、版本/控制 CAS、只读接口、历史数据隔离、CLI 冻结参数恢复及各阶段消费者。JS 语法和本次修改范围的空白检查通过；用户组会文件原有 EOF 空行未修改。未运行 live 模型、未激活真实课题，不证明科学有效性。Registry 保持未提交实现状态，不补造验收 commit。

## 6. R3 科研动作与用户待办（离线工程验证通过）

2026-10-23 X49 最终冻结源码回归：`python tools/test_runner.py run -- tests/framework -q -rs`，**700 passed、3 skipped / 272.11s**。跳过两组未安装 Playwright 的浏览器测试与一项未准备 Docker 环境的测试。源码指纹 `50214c58e5aaeca780aefbfad8ff12d9a45c183f6203f77b3eb8e9d8a33bd2be`（271 个 Python/测试/pyproject 文件，运行前后一致）。前序失败、补验和保护文件/旧库哈希见现有能力记录的 `offer_contract_validation`；不将离线通过解释为真实科研有效。

新 Policy 冻结配置使用 `policy_protocol=research/offers-v2`（`P333-X49`）。模型一次选择 Offer 并填写 typed `research_task`，包括研究理由、问题、材料、查询或改法及预期信息。精确 mandate、observation、contract、目标/父版本、family、selection revision、job 和预算权限由程序绑定。原选择、Offer 和编译结果分别持久化；旧决定不得自动套用新协议。动作审计完成后再次检查快照，过期决定重新观察。旧 `research/v1` 和 stage-policy 仅保留已冻结历史/明确 fake 回归用途。

`edara-policy bootstrap` 显式接收 `--mode`、`--budget-microusd`、`--idempotency-key`，并支持原 `--execution-id/--resume`；本轮离线验收使用 fake 边界，不授权 live。TopicPlanner 与启动审计各有真实 child job，使用冻结 prompt/input/profile；失败后通过原回执或 raw 恢复。 首次消费、启动重放和轮次绑定统一读取已验证的有界字段纠正回执，同时核对原始角色的请求与 profile。保留原始无效响应、纠正子调用及费用；纠正不替代独立启动审核，也不改变有效的否决判词。零种子不表示禁止检索，多种子不表示证据充分。新契约必须给出有效 scope 与分阶段必答 RQ 引用，允许只有一个明确 RQ；已有契约不被 bootstrap 自动覆盖。

`P333-X50` 增加可选的 `bootstrap --require-supplementary-search`，默认关闭，开启后冻结进原启动请求与 mandate；恢复时省略参数复用原值，不能用新的 run 或省略种子清除要求。它是运行完成要求，与 R1 科学资格分开，不规定先读种子还是搜索，不规定最少新增论文数。Policy 观察包含 `run_requirements` 及真实查询引用；结论任务的 `search_dispositions` 引用已完成的查询，说明选择哪些来源或为何无有用材料。独立行动审计核对这一处置，终态从原 Policy/scout job、实际来源请求回执和审核绑定重新计算，不能凭模型自称完成。

有要求但尚无成功补充检索时，`design_ready/inconclusive` 结论入口不可执行；检索已成功（允许零命中）后可填写处置并提交结论。R1 合格设计不会因此被改写为科学否决。预算、unknown、资源不足和用户停止仍可结束执行，返回 `validation_complete=false`。读取资格或任务完成状态不派发模型、不初始化旧库。

arXiv 检索保存实际请求变体、HTTP 状态、响应字节数和 hash；中文查询必须实际发送，空查询、HTML、错误 feed 或网络失败不能冒充成功零命中。查询恢复可复用原成功回执，不重复发送；旧无传输证明的缓存不能自动满足本次 live 要求。

已有 OpenAlex、Semantic Scholar、Crossref 同样保存实际传输回执；多源任务逐项记录成功、失败、不可用及返回数量。429 的等待依据持久保存，受限来源不在同批继续重复发送；健康来源可以继续。补检成功与结果处置分别计算：`search_completed=true` 表示已有可核验搜索；`completed=false/search_disposition_required` 是终态报告待办，不禁止读取种子、正文准入或后续科研动作。

Policy 概览中的 Scout 历史使用只读投影，避免在结果、近期步骤和运行要求中重复展开相同文献包；完整查询结果仍由原 job 和 `inspect` 读取。投影须声明省略范围和确切详情引用，不能改写保存的查询、Review 材料、科学正文或费用。上下文预检仍对实际完整请求生效，概览压缩不能被称为任意规模或任意科学材料的自动恢复。

`P333-X52` 的新行动审计冻结 `semantic-policy-audit/v3`：source 是来源记录或检索元数据，upload 是待准入文档，evidence 是已准入正文证据，problem 是研究问题或待解决缺陷。审核包提供本动作的真实目标和材料；已解析来源的 section 读取也绑定确切 paper 及所选 section 元数据。条件对应的合法 alias、输出目标和期限由同一规则生成 schema 并在编译时核对。来源不能作为 admitted_evidence 或 problem 使用，程序不删除或改写无效审核条件。旧 v1/v2 job、system、packet 和编译记录按保存协议精确回放；无效旧 raw 仍然失败，不以换 ID 重抽审计来恢复。

`P333-X53` 保留 `SemanticAudit` 的严格编译，另提供 `audit-empty-null/v1` 本地表示恢复：只处理未声明的顶层 `null` 字段，至少有一处；非空未知字段、已声明字段和嵌套内容均不改写。恢复后仍完整验证原协议的字段、引用、要求与期限，并在原 R2 `execution_processing` 追加不可变记录，保留原 raw hash、规范化 hash、移除字段和原错误。旧 model-json 处理、响应、失败与费用不覆盖，也不调用模型修复。

`edara-policy audit-recovery-preview --workspace <workspace> --step <failed-step>` 只读核对原 Policy 选择、审计 raw、科学快照和预算。准备执行时使用 `run --continuation-from <failed-execution> --recover-audit-step <failed-step>` 及原授权配置：原执行仍为 failed，新执行通过既有 `execution_continuations` 复用原 Policy/审计调用，第一步直接消费相同决定。唯一恢复命令回执防止重复续接；提交与后续派发仍重查 R1/R2。科学输入变化、原动作已派发、unknown、缺原回执或未声明的非空未知字段均拒绝，不自动重新审计。恢复后的后续科研工作仍可能产生正常费用，不扩大课题额度。

`P333-X56` 的新 Offer 输入合同为 `offer-input/v1`。Policy 可通过 `target_ref`、章节 `section_refs` 和 `page` 确定具体目标；引用目录提供类型、标题/身份、论文关系或执行状态，不需要按不透明 Offer ID 猜测。事务绑定仍由程序写入，模型不能在 `research_task` 重写 paper、section、page、head、TopicContract 的绑定或预算。历史无该标记的冻结包保留原 schema、ID 与公开字段。

首次创建 Idea 的模型任务必须有非空 `motivation`；对应 schema 与编译器使用同一类型。其 evidence/RQ 引用在 schema 中限制为当前目录的相应类型。正式 Idea 作者 schema 由实际证据包生成：`evidence_ids` 必填、至少一条、仅限本次已准入正文 evidence。作者 packet、共同输出校验和报价使用相同约束。缺失、空列表、包外引用都不通过格式恢复补写；字段合法也不等于通过独立科学 Review。

新作者合同版本为 `idea-evidence/v1`。旧已有 operation 只能在全部科研输入严格一致时使用原 system/user 和冻结 schema；仅 schema 展示与合同版本的演进不强制重买旧输出。旧原响应、已完成格式修复、job 时间、失败与费用保留。该修复未改变 token 估算公式或预算预留：精确 tokenizer/端点计数仍是后续工作。

`P333-X58` 的新行动审计协议为 `semantic-policy-audit/v4`。审计包提供 mandate 目标阶段、各阶段必答 RQ、现有版本、可用动作、预算与未读范围；Policy 与审计均须区分“不能支持经验主张”和“继续研究设计已无价值”。没有实验结果、没有直接匹配的文献，不单独构成结束设计任务的理由；仍允许有依据的 inconclusive，不强制生成候选。来源的 processed 仅表示选定提取范围完成；搜索已执行也不代表全部命中已检查或范围穷尽。

conclude 的审计条件使用独立的 `target_type=conclusion`，绑定与实际提交共用的 `proposed_report` hash，不伪装成 Idea 条件或临时 problem 引用。当前输出要求只有独立审计提供 `fulfillment={judgment:confirmed,report_refs,reason}`，且所指非空字段属于这个确切报告时才算有履行证据。原 approve、作者声明、把要求文字复制进报告或清空下一次审计数组均不能关闭要求。缺证明的要求保存在现有问题记录中，后续审计通过 `prior_fulfillment` 核对原条件；程序保留其原文与期限。未来限制单独携带且保持开放；已跨过的 before_method/before_proposal 限制不能随 design_ready 继续推迟。报告修改使原履行证明失效；报告的最终接受仍不等于经验结论成立。

旧 v1–v3 审计请求继续按原 system、schema 和绑定读取。对 v3 conclude 因空目标规则拒绝的非空要求，现有 `output-recovery-preview`/`output-recover` 提供显式 `conclusion_obligations` 本地解释：仅扩展这两个报告条件数组的目标承接，校验其余原字段、引用和期限；不修改原请求、响应、失败、费用或任务终态。预览中的 `ready` 仅表示可追加解释回执，`conclusion_ready=false`，旧要求全部未核验。本地处理任务没有独立审计权限。没有原完整回执、传输 unknown、非空未知字段、非法引用或期限时拒绝迁移。之后等待中的原 run 可消费已保存解释，但开放要求仍阻止 conclude 提交；不能把恢复当成原停止理由已获新协议验证。

Offer 上的 action cap 是授权上限，不是预留或虚构的精确价格。作者报价使用科研任务、完整材料和审计要求；新 Review 在发送前检查尚未开始的全部独立 reviewer 请求的报价，不能缩成一票。仲裁在出现实质分歧后按实际输入由 R2 检查。最终每个 operation 原子 reserve/claim，预算不足保留原事实；已有 raw 的本地处理不因再次计算新报价而重购原工作。

`P333-X59` 增加通用 `json-single-closure/v1` 本地语法证明。仅适用于已完整捕获、模型身份与请求绑定可核验、`finish_reason=stop` 且原 JSON 解析失败的文本。穷尽字符串外词法边界，只尝试插入一个 `}` 或 `]`；保留全部原字符、数字字面量、顺序、完整围栏及换行。先用保序键值对树判断结构唯一性（包括会产生重复键的候选），唯一后再拒绝重复键/非有限值并校验原冻结 schema，该v1证明不使用schema挑选层级；X70只对原冻结字段结构另行证明，见下段。缺引号、值、逗号、多处缺失、截断、unknown 或多结构均拒绝。公开的本地扫描上限为256 KiB与2048个词法边界，超限表示不能穷尽证明，不选择已发现候选。

原 `model-json/v1` 失败保留，新解释追加为 `model-json-single-closure/v1`，保存原/新内容hash、插入位置与字符、原错误及原raw/request身份。读取回执会从原文重算证明；原响应、模型配置、费用和attempt不变。新完整响应可在同一授权处理链中本地恢复；旧响应通过现有 `output-recovery-preview`/`output-recover` 预览及显式应用。查询零写入，应用受R2控制和consumer绑定约束，不购买替代决定。语法可恢复不等于结束建议有效：仍须通过原schema、Offer编译、R1/R3前提及独立行动审计；科学要求与补检处置不能删除。

X70：语法v1因字段层级多解而拒绝时，允许原冻结OutputContract的结构投影消歧，不接受调用者新传schema作为依据。保留字段/类型/required/闭合对象与本地引用；忽略enum、const、数值/长度范围等值约束，oneOf按形状anyOf判断。包含条件规则、$id资源重定位等不支持的结构则明确阻塞；重复键候选不能被丢掉以制造唯一解释。多解仍阻塞。原文只增加一个 `}` 或 `]`，不删非空字段、不改要求/引用/verdict/数字/顺序。结构可恢复后仍须通过完整原schema和消费者。新证明追加为 `model-json-contract-closure/v1`，旧v1回执仍按旧算法重算，不原地升级。

继续使用 `output-recovery-preview`（零写入）与 `output-recover --expected-request-hash ... --raw-id ... --idempotency-key ...`（正式零费用应用）。格式恢复不能把Policy的修订决定改成生成Proposal，也不等于下一动作已经获准执行。当前交付仅保存step33预览，未对真实库apply或resume。


新的研究snapshot另标注运行结果时序与动作结果：running/queued/draining中的旧root.result为 `previous_boundary`；step的done只是步记录，`action_outcome`保留实际status/code/error，not_executed明确标为未执行。检索available仅表示允许尝试，不保证平台当前健康；历史403/429只描述原查询。标注只加入新snapshot，不改旧冻结观察及请求，也不改变实际调度或科研约束。

| 动作 | 一次委派的结果 |
|---|---|
| `inspect` | 有界读取指定版本、材料、问题或运行事实 |
| `seek_evidence` | 明确查询的 reference 结果；不自动准入或宣称证据充分 |
| `admit_evidence` | 指定来源的解析、引用保真和 evidence 准入；不自动改稿 |
| `assess_evidence` | 指定证据对具体问题的评估；不授予阶段资格 |
| `author_artifact` | 一份绑定精确父版本与材料的 Idea/Method/Proposal 新版本；不自动评审或选择 |
| `review_version` | R1 原版本绑定审核包及统一资格结果；未决操作按 R2 恢复 |
| `select_candidate` | 指定 eligible 候选、逐项比较依据和原子选择回执 |
| `focus_candidate` | 将研究关注切到指定当前 Idea；不授予 promotion 或清除家族历史 |
| `conclude` | 分类结论：正常交付保留范围、证据与未解决事项；提前科研停止另需考虑过的替代行动 |
| `request_user_input` | 持久 `needs_user_decision` 或 `needs_resources` 待办 |

派发先检查所需配置、凭据、检索参数和材料，再写 scientific admission。预检缺资源会留下可回答的待办，不占科学工作次数；已经产生的决定/审计费用仍留在 R2。资源补齐后须重新观察并提交具体动作，不能把待办回答当资金或模型调用授权。

上传准入使用 `parameters.source=uploads`，按已登记 manifest 的 `document_sha256` 选择实际文件；模型不能传入任意路径。选中内容核验后保存至 `inputs/admitted/` 的不可覆盖字节快照，随后走实际 P1a 解析、引用保真与 evidence 准入。文件变化、缺失或快照冲突必须显式失败。检索 metadata 标为 rejected 的来源，只有精确 `admit_evidence` 动作及其已完成、可核验的 approve audit 才允许读取正文；旧筛选记录保留，读取许可不等于科学接受。

结构化调用保存完整 schema、`output_channel` 和处理版本；最终报价包含实际 wire 上的全部 schema 和材料。v1 请求按原冻结权限回放，历史 `author_format_repair` 只读取既有回执。X60 的新 Policy/设计作者使用 `structured-output/v2`，其草稿纠正另记 R2 child operation，不与无损格式恢复混用。

### X60：动作契约与草稿纠正

- 新动作使用 `offer-input/v2`、`policy-action/v1`、审计 v5。输入 schema、引用种类和消费者来自同一动作登记；旧请求不替换合同。
- 本地无损恢复优先。新 Policy 只可纠正同一 Offer 的未执行任务；新作者只可在原任务和材料内补全草稿。每个原输出最多两次额外模型调用，次数跨重启、执行和配置保持，费用计入原动作及课题累计额度。
- Reviewer、arbiter、行动审计不购买新的科学判断。非空未知内容、缺 verdict、含义不唯一和程序接口矛盾会保留并阻塞；修订科学对象走 R3/R1，不反复改票。
- `output-recovery-preview` 和 operation 详情增加 `correction`：权限、已分配次数、历史、锁定字段、待复验项和完整输入报价。报价为只读预览，实际派发再检查预算与控制。模型纠正走原消费者续接；现有 `output-recover` 的零费用本地入口不能启动付费草稿改写。
- 原 raw、原失败和费用不改写。响应已保存则本地复验；未知传输不重发；只有明确未准备/未发送的槽位可按原身份续接。纠正成功仍显示待审，不能显示科学通过。
- 新约束记录 origin/strength/applies_to/source_ref。Planner 的筛选建议不再变成用户设计硬约束；旧文本来源未知时明确保留 legacy 标记，不能自动升级或清除。

X60 的最终离线闭环为92.08秒，通过真实 PolicyLoop、Dispatcher、R1/R2、SQLite及材料驱动 mock transport，包含 Policy 参数纠正、Method 草稿补全、Idea 科学拒绝后的新版本审核，终态 `design_ready` 且无经验结论。首次闭环在711.43秒发生所有权丢失，未被计为通过；修复纯 schema 重复编译和心跳短锁处理后才重跑通过。未调长租约、未缓存资格、未运行付费 live 或实验。

2026-10-24 续跑预检补齐同一执行的范围变更边界：已提交动作先恢复回执；未提交步骤的冻结 contract/mandate 已变时，在选择或审计调用之前经 R2 安全 supersede 并重新观察。原步骤错误与结果保留，事件保存旧 job 状态/诊断；unknown/在途使整次 supersede 回滚。仅费用或历史变化不使步骤过期。14个定向案例分批通过（首轮13通过、1个既有人工编辑恢复案例失败，修正错误分类遮蔽后该例通过），证据见 `current-capabilities-v1.json#scope_resume_validation`。

### X65：Review交付要求与结论附注的原回执恢复

新审计默认v7，旧v1–v6继续按原冻结包核验。Review的`action_output`要求属于审核交付；显式版本目标的科学内容条件仍属于原制品。交付义务连同修改建议进入确切版本的审核包、必答条目和引用验证；它们不靠作者声明、空数组或总分关闭。

两种恢复均沿用现有 `output-recovery-preview/output-recover` CLI和operation HTTP接口：`review_output_binding` 保留旧误绑定行并追加其Review目标解释；`selection_list_note` 将已声明的附注原文追加到原列表。预览列出义务或逐字段移动、原操作、request/raw身份、零模型调用和后续复验要求。恢复不会授予科学资格或结束权限。

旧Review任务因该绑定错误未执行时，显式恢复后可复用原决定和审计，仍核验原版本/依赖，并运行真正的独立Review。若旧结束决定依赖已消除的stale状态，结构恢复后的决定仍会被当前状态检查拦住，不能直接购买结束审计或发布报告。旧失败、响应、要求和费用不改写。

本轮仅准备通用修复和只读恢复预览，没有应用真实课题恢复、重启工作台或运行Policy。验收范围与原始失败见 `current-capabilities-v1.json#review_output_obligations_validation`。

### X63：纠正元数据继承与已付费响应恢复

新纠正请求使用 v2，继承原角色已声明的元数据规则；同名不同值拒绝，科学字段仍按原 schema 校验。失败路径统一读取已核验元数据后的 payload，不把 raw 中的协议字段再次当作未知科学内容。后续纠正仍携带原任务和当前失败草稿，不补造科学字段或取得 Reviewer 权限。

旧 v1 继承漏项使用现有 `output-recovery-preview` / `output-recover`，目标为那次已付费纠正的 operation。预览返回 `recovery_kind=correction_metadata`、逐字段解释、原父操作、旧失败及零调用要求；apply 只追加本地解释和命令回执。再续接原作者消费者时优先复用该解释，不重新购买纠正、不重置两次槽位、不改原失败 job、费用或 raw。消费者仍核对原任务依赖；草稿成功保存不代表独立 Review 已通过。unknown、截断、回显不一致、真正未知内容或原绑定破坏不能恢复。

### X62：作者跨字段纠正与检索验收

作者诊断保留字段路径、实际引用、合法集合和关系规则。schema 合法但 baseline/factor/level 引用不合法时，只允许原作者按冻结任务进入原有两次纠正槽位；程序不猜测 baseline。未知业务校验仍阻塞。原响应、旧失败、科学要求和费用不改写，纠正结果仍为待独立 Review 的草稿。

恢复预览现在显示 `consumer_valid/consumer_correctable/consumer_diagnostics`，并区分已有纠正 raw 与需要新发送的操作。已有 raw 先本地复验，不预留下一次调用；unknown 继续等待原操作。原作者槽位复用原决策、审计和科研准入；原精确依赖变化会阻断，无关证据增加不替换原材料。X64 取消按窗口截断：旧 checkpoint 保留为历史，恢复后能否继续由实际授权、预算、控制和科研状态决定。

补充检索验收使用原版本化 Policy 请求验证器及统一消费回执，支持历史内联 schema、紧凑投影、已核验元数据回显和授权纠正。当前契约、mandate、Offer、决定、来源结果与传输证明均须匹配。`search_completed=true` 只证明检索发生；`completed=false/search_disposition_required` 仍要求 Policy 说明处置并通过独立行动审计，不能自动关闭。

本次验收和真实库只读准备结果见 `current-capabilities-v1.json#author_search_contract_validation`。没有应用真实作者纠正、启动 live、重启工作台、恢复监测或增加预算；后续续接需显式授权并重新核对控制、源码、精确依赖和余额。

### X61：作者交付时限与原审计恢复

X61 引入 v6；当前新请求使用 X65 的 v7，旧请求解释保留。作者 `output_requirements` 的 `action_output/action_completion` 表示当前草稿须呈现的内容，保留原时限，并在当前产物的独立 Review 中核验。它不是“作者提交即可完成要求”，也不允许放入 carried limits 或对已有版本的 review 使用。未审核交付项显示 open。

旧 v5 请求不重写为 v6。使用现有 `output-recovery-preview` 或工作台 operation 恢复预览，可以检查 `artifact_delivery_requirements` 的原协议、目标协议、逐项交付绑定、全部审计内容和原始错误。`ready` 只表示本地解释可应用，`scientific_requirements_fulfilled=false`、`publication_allowed=false`。明确执行现有本地 `output-recover` 后，仍需单独续接原 Policy；原审计消费者复用持久回执，不再次请求模型。

本次真实失败发生在 Idea 作者之前：v5 审计共有4条输出要求，前三条使用了目标规则不允许的 `action_completion`，第四条合法。原 schema 与 compiler 一致，未出现不同版本混发；提供方端点实际是 prompt 模式，未提供严格 schema 保证。修复没有把前三条改成 `this_stage`，也没有删除其他7条前提、4条后续限制和2条修改建议。

X61 定向验证为103个不同案例分批通过：新交付全链14、原回执恢复22、既有审计/要求/结论恢复/API相关67。交付测试首轮有1个测试构造错误，修正后14项补跑通过；未重跑完整科研闭环或无关浏览器/Docker测试。真实回执只读预览 ready，未应用恢复、未购买审计、未启动 live。源码与证据见 `current-capabilities-v1.json#artifact_delivery_requirements_validation`。

输出通道按实际端点声明：官方 DeepSeek Chat Completions 默认使用有官方文档依据的 `json_object`，这仅保证 JSON，不保证 schema；没有端点声明的转发服务使用明确标记为能力未知的 prompt 通道。可在新 profile 中声明 `structured_output={mode,endpoint,evidence,verified}`；`json_schema` 必须有匹配当前完整 endpoint 的显式能力依据。不得静默换端点、关闭 thinking 或把上游能力当成转发端保证。本轮未发能力探测请求。`max_available` 仍按完整实际请求、端点能力与 R2 余额计算。

共用恢复只解释原 raw：未知顶层 null 留痕移除；已声明的 `protocol` 等回显必须严格等于原请求，否则阻塞。科研 payload 中合法的同名字段不被截走。非空未知字段、缺失 verdict、改变要求或引用等错误进入 `output_blocked`/R2 waiting，不成为科学否决。原错误、处理历史和最终原因同时保存；仅有 `model-json` valid 不能说明角色输出可用。

恢复预览只读，恢复提交复用 R2 的零费用执行身份、控制检查和 continuation；处理成功不等于原动作已发布。 CLI 为 `output-recovery-preview --workspace <workspace> --operation <id>` 和 `output-recover --workspace <workspace> --operation <id> --expected-request-hash <hash> --raw-id <raw-id> --idempotency-key <key>`；HTTP 为 `GET /operations/{id}/output-recovery-preview`、`POST /operations/{id}/output-recoveries`，均位于现有工作区前缀下。提交返回已持久化 execution，工作台单独显示处理事实，不自动恢复 Policy。原消费者续接仍核对当前版本、scope、依赖和控制。历史 `audit-recovery-preview` 与 `--recover-audit-step` 作为兼容入口，使用同一处理边界；缺原响应的 unknown 不提供盲重发。

当前可证明的表示变换均在本地完成。显式格式整理入口也先本地恢复，不为已能确定性处理的输出创建付费子 job。无法锁定全部科学内容时不购买一次试修。预留的单次整理槽位绑定原 operation，跨 run、配置和处理器不重置；当前角色未启用需要模型的表示规则。

`p2.supplement.run_request` 保留显式补证入口，但补证后返回 `scientific_follow_up=policy_decision_required`；不会再自动 retarget、review、promote 或重做 Method。`retarget` 仅记录绑定当前版本与证据的影响反馈，不改变科学选择或审核；词项重叠只是待判断线索。`edara-flow full --auto-supplement` 补证成功后返回 `awaiting_policy`，不自动重写 P3 或运行 P4b。显式 P1–P3 批次仍保留。

mandate 默认候选目标 2、活跃上限 3，按当前 Idea artifact 计数，包含同 family 的 fork；同 artifact 修订不占新位。`direction_abandoned` 有 version 时默认只放弃其精确 Idea 候选（Method/Proposal 沿父链定位）；无 version 且显式 family 才默认放弃整族。机器 scope 可指定 `level=candidate|family|route`，route 须绑定 `strategy_window_id`，仅关闭路线、不释放候选位。重新激活需审计、原因和可用容量，family 累计历史保留。

未配置科学额度时不另设低的全局修订硬上限。同一次作者修订及其进展审计、阶段 Review 合计一轮；默认同一问题/策略连续 5 轮独立核对无进展才关闭路线。技术故障不计科学无进展，新增资金、改名或新 run 不清除原失败、unknown 和授权记录。

Policy 不再接受 `--max-steps` 或新 API 的 `max_steps/auto_continue` 设置，也不以100步、10步或旧窗口完成数停机。原步骤和回执先恢复，完成或过期的槽位不重复派发，新动作沿用递增编号。预算、用户pause/stop、unknown和科学结论决定是否继续；取消步数不增加资金或修订权限。旧窗口记录保留查阅，当前调度不创建或依赖窗口。历史兼容接口仍核对授权、控制、绑定和预算，但不检查凑满步数。

崩溃发生在科学动作提交后、step/outcome 落盘前时，恢复核对原 job 和实际原子提交回执，补记同一步而不再派发。撤销选择使用 `select_candidate` 的 `parameters.operation=withdraw`：经过真实动作审计与 R1 精确选择检查，再进入禁止网络发送和预算预留的维护边界；必须没有在途调用或其他可发布 job，不能借维护权限调用模型。撤销保留旧版本、审核、费用与 unknown。

来源恢复必须证明原 action 的真实 P1a 后代或本地复用事实；别的 job 已处理同一论文不构成本 job 成功证据。部分准入只允许其自身新增 evidence 改变恢复快照；外部改版、撤销证据或新增材料仍使旧决定过期。原来源调用 pending/unknown 时，新的准入 Offer 被阻塞；原 operation 继续按 R2 恢复。只排队尚无 attempt 的 Review 同样可以恢复原 bundle。

材料页按 collection/cursor 读取。`P333-X55` 的 `material-window/v1` 只展开最近 5 个研究动作里的 inspect；同一目录仅保留最新检查页，当前对象、未解决问题和未决动作明确引用的材料继续保留。默认材料按真实登记顺序显示较新条目；引用合法性和科学相关性不由这个排序决定。分页提供起点、上一页、下一页、collection hash 与旧游标是否过期，历史 inspect 记录原样保留。

新 Policy 请求使用 `policy-selection-packet/v1`。程序在发送前按完整内容身份合并相同 task schema，Offer 只带 `task_schema_ref`，实际输出合同从同一字典生成；不同约束不能合并。`policy-observation/v1` 保留当前研究对象、资格、约束、问题、预算、unknown 和未解决要求；近期保留 5 个步骤、12 个 outcome，以及被当前依赖明确引用或仍未决的旧记录。最近一次显式 inspect 的完整正文保留；历史执行配置、重复来源状态、family 的重复 outcome 改为结构化摘要、hash 和可读引用。正负结果遵循同一保留规则，不调用模型总结或改变科学结论。

旧记录可通过 `inspect` 读取确切 step/job/source/family/execution；`collection:policy_steps`、`collection:outcomes`、`collection:executions` 支持发现与分页回读。原始 DB、ReviewPacket、原请求和响应不被投影覆盖。已有发送记录先核对同一冻结输入，再使用原 system/user 重放，不把新投影套在旧 operation 上；回执核验同时支持历史内联 schema 与新的共享 schema。

容量验收必须经过 `LiveModelClient.prepare_json`，包含 schema、消息转义和实际 response_format，不能仅用原 system/user 直接调用底层 `prepare_call`。投影不能保证任意长度的必需科学正文都能装入上下文；超限时仍应拆任务或提供经过验证的计数能力。

当前 `canonical-request-utf8-bytes-plus-1024/v1` 按完整 HTTP JSON 字节数加 1024 计算保守估算，`input_bound_is_token_count=false`；它不是当前端点已认证的 tokenizer 计数或普适数学上界。35 条已保存调用显示 Policy 估算约为实际 prompt_tokens 的 3.15–3.51 倍，提取约 5.97–8.19 倍。外层 JSON 转义、协议字段、不同 token 切分和固定余量均影响差异。上下文拒绝现明确写“保守估算”，不能据此宣称提供方实际超限。

本次未改变冻结估算器、定价或 R2 预留公式，也不按历史倍率缩小硬预算。后续准确计数需分别绑定端点、模型版本、tokenizer/chat template 和工具/schema 编码；上下文估算与费用预留应分别记录。旧 operation 保持原估算器和报价，实际结算继续使用 provider usage。DeepSeek 官方字符比例本身注明为近似；Z.AI 的 tokenizer API 文档不能直接证明 AutoDL 转发模型支持同样计数。官方依据见 [DeepSeek token 用量](https://api-docs.deepseek.com/quick_start/token_usage/) 与 [Z.AI tokenizer](https://docs.z.ai/api-reference/tools/tokenizer)。

### 6.1 科研反馈 API 与最小 UI

以下路径接在 `/api/runs/{run_id}` 后。GET 只读，不初始化旧 schema；返回科学内容快照，不因读取重做模型判断。

| 路径 | 行为 |
|---|---|
| GET `/policy/observation` | 科研快照、授权、当前候选/资格、问题、合法动作、技术阻塞与最近结果 |
| GET `/policy/decisions/{step_id}` | 原 observation、decision、audit、action/result 的持久记录 |
| GET `/families/{family_id}/progress` | 方向累计工作、策略窗口与独立进展核对 |
| GET `/research-requests` | 用户待办、关联授权及已保存回答 |
| POST `/research-requests/{request_id}/responses` | `answer`、`expected_mandate_version`、幂等键；保存回答，必要时追加明确的 mandate 变更 |

回答通过本地零费用命令保存，不自动发模型请求、不替代 R2 grant、不自动扩大资金。无 TopicContract 时可以留下检查结果或资源待办，不应自动编造研究问题或科学契约。当前静态 UI 只增加科研决策摘要、步骤详情、方向进展、待办回答和结论展示；R4 的整体布局、版本编辑和交互重做未包含在本轮。

### 6.2 结论与 R5 交接

`design_ready` 必须对应当前合格 Proposal 和完整、精确的 Idea/Method 父链，并落实到期 requirements；它仍标记 `empirically_validated=false`，只交接 ExperimentPlan 设计。`direction_abandoned`、`inconclusive`、`needs_user_decision`、`needs_resources`、`technical_blocked` 与用户 stop 各自保留原因，不能统一显示为科学成功或失败。R3 不启动实验 Executor；ExperimentPlan、资源协商、执行、结果审计和科学结论回流属于 R5。

## R4 工作台基础接口（历史离线工程验收）

新工作台仍由 FastAPI 同源交付，不需要 Node 构建服务。启动可使用 `edara-ui --data-root <data-root>`；重复 `--workspace <existing-workspace>` 可挂载既有课题。显式 data-root 提供新课题和 profile 的写入位置；未配置时仍可操作已挂载课题，但新建课题和 profile 保存明确不可用。首次创建或保存才建立相应本机目录，GET 不建目录或初始化研究 schema。

R4冻结版本当时提供课题与目标、候选与证据、方案与实验、审核与待办、运行与费用五个入口，模型配置在导航底部；当时R5尚未提供可执行ExperimentPlan。后续研究树、批次、原子证据、资源及按需历史入口见下方X92–X95，不能把R4界面范围当作当前能力上限。科学资格、实际执行状态和费用各自显示，历史accepted、原始审核及旧制品保留，不升级当前资格。

| 接口 | 工作台行为 |
|---|---|
| GET `/api/workbench` | 主机能力：显式写根、课题创建与 profile 保存能力；不返回凭据值 |
| GET `…/research-state`、`…/workbench-state` | 同一 R1/R2/R3 快照与人工 ui_actions；只读投影，不另建状态库 |
| GET `…/versions/{version_id}`、`…/versions/{version_id}/review-packet`、`…/versions/{version_id}/reviews` | 确切内容、当前资格、依赖和系统 scope 投影 |
| POST `…/artifacts/{id}/versions/preview` | 结构验证、字段差异及受影响后代；保存仍使用原 R1 版本命令 |
| GET/POST `…/topic-contract/versions`、POST `…/topic-contract/preview` | 研究问题、范围、必答集合和约束版本；CAS/幂等及 mandate 同步 |
| GET `…/evidence-browser`、`…/evidence/{id}`、`…/sources/{id}/sections/{section_id}`、`…/sources/{id}/content` | 分页过滤、已核验 quote 定位和登记来源读取，不接收任意文件路径 |
| GET/POST `/api/model-profiles`、`/api/execution-profiles`，POST 对应 `/validate` | 不可变配置版本、静态校验、环境变量存在性；不测试网络 |
| GET `…/budget`、`…/operations` | 原账本 scope/grant 明细和过滤分页；总额不按当前页计算 |

发布前检查 preview 中的改动与失效范围；409 保留本机草稿并要求明确处理冲突。只保存草稿不形成研究版本；相同命令重放复用原回执。停止与暂停显示请求和生效两个阶段，unknown 无忽略或盲重发入口。追加预算不自动恢复运行。

普通 UI 新课题标记为真实研究工作区；该标记不发起模型请求，但排除 fixture 审核资格。离线示例使用隔离数据，不把 fake profile 用于真实课题。

Policy 启动请求可指定 `execution_profile_version`；独立审核使用 `/reviews?execution_profile_version=<version>`。配置选择按实际操作校验必要角色，完整但无效的审核套件仍拒绝；未提供其他专家时由 R3 明确等待资源。已有执行不热切 profile，后续 profile 修订只作用于新执行。旧 CLI 启动时配置仍可在界面明确选择，并在提交时冻结。

验收使用隔离 SQLite、固定模型响应及 Python Playwright：框架 **582 passed / 159.74s**（单独忽略 browser 文件）；浏览器完整文件 **13 passed / 32.40s**，使用本机 `msedge` 无头模式。两项分别执行，不合并成一轮测试数量。249 个源码、测试、静态资源与配置文件的摘要在最终框架运行前后相同；浏览器使用相同冻结产品代码。

浏览器环境可设置 `EDARA_UI_BROWSER_CHANNEL=msedge` 使用已安装 Edge，或使用另行安装的 Playwright Chromium。开发依赖可通过 `.[ui,dev,ui-test]` 安装；本轮没有下载浏览器或调用 live。三视口、草稿/409、丢响应后的版本与授权回执恢复、原始审核、来源安全、控制收尾和文字对比度均有实际浏览器检查。wheel 在隔离源码副本构建，11 个静态资源、新后端模块及 edara-ui 入口逐字节核验，原仓库 build 目录未改动。

前一框架回归为 581 passed / 1 failed：旧预算断言把新增零费用 run scope 导航当作金额变化，修订后继续严格核对所有财务字段与 grants。早期浏览器还发现审核渲染语法、否决理由 str/dict 兼容缺陷，并修正了测试同步/import 问题。完整失败与修复记录见 `evaluation/manifests/current-capabilities-v1.json#r4_validation`。Registry 全量历史格式问题仍保留，R4 条目单独检查；不把测试通过当科学有效。

## 7. 测试与证据

- 测试统一走 `python tools/test_runner.py run -- ...`，使用仓库外隔离目录、fake provider。
- R1 最终完整 `tests/framework` 为 **328 passed / 82.64s**，前轮 312 passed / 4 failed 后修复复核；定向检查还出现过 fixture 缺字段与错误码断言问题，追加 HTTP 来源保护后再次确认最终源码。具体范围和未提交源码摘要见 `evaluation/manifests/current-capabilities-v1.json#r1_validation`。旧 243/249 passed 不是 R1 验收。
- 不要用测试数量、fake node 数、artifact 数代替科研价值；P3 的阶段资格仅允许进入 ExperimentPlan 设计，不宣称科学有效性。
- 历史证据：`evaluation/manifests/p333-*.json` 原样保留；P0 基线见 `evaluation/manifests/p0-baseline-20261020.json`。
- R3 最终完整回归为 **550 passed / 155.10s**。230 个 Python 源码、测试及配置文件的摘要在运行前后相同；前序完整回归出现过 485/2、488/1、547/1 的通过/失败结果，修复与后续补验均保存在 `evaluation/manifests/current-capabilities-v1.json#r3_validation`。中间 511 和 548 项全通过后，因发现新的接线问题继续补验；不叙述为一次无失败验收。Registry 仍为未提交的 `in_progress`，无 live、真实课题启用或科学有效性验收。
- R3 条目的 schema、baseline hash、路径及测试引用单独检查通过。Registry 全量工具仍报 `features[167].implementation` 含不支持的 `maintenance` 字段；原 X42/X43 与 HEAD 完全一致，未改写历史条目，也不宣称全量 Registry 验证通过。

## 8. 历史与旧入口

旧 `maintenance-preview/apply`、逐案 guard、attempt/continuation、旧 19 命令在 P0 只作为历史参考；P2 归档/移出主线。旧 run 的读取使用其冻结包和只读 observer，不使用当前开发树。旧架构/操作说明见 [history/README.md](history/README.md)。

## 9. 当前原子证据、DFS、批次与按需历史（P333-X92–X95）


### 原子补证的离线与恢复边界（P333-X92）

新 `research/offers-v2` 配置冻结 `atom_evidence_limits`；恢复已有执行不补写该字段。需求的范围和停止边界一经保存即保持固定。停止需求仍可检查历史，不能用新查询或新 job 重新开户；未完成轮次只能恢复原 action/operation。原始 HTTP、失败、Review 与费用留存；unknown 仅适用 X125 的精确纯模型恢复，外部动作不继承该权限。模型格式恢复沿用已有输出恢复路径；缺访问、预算和服务不可用保留等待，不记科学无新增。

当前验收只使用固定 HTTP、临时 SQLite 与合成来源。暂停的 revision8 历史课题不恢复，也不自动成为批次成员；真实小批运行需另外授权 Topic、资源和预算。


### 显式启动到准备完成的研究树（P333-X93）

执行profile同时指定 `research_tree`（protocol=`priority-dfs/v1`、completion_target=`preparation_ready`）、`authorization_scope=research_preparation` 与原有 bounded `preparation` 配置。正式Policy启动入口验证角色与授权；不从旧Plan-only、旧preparation或paused执行推断新权限。已冻结旧执行按原配置恢复，GET `/api/runs/{run_id}/research-tree` 只读且不会使历史Topic加入DFS。

上游版本替换造成路径失效时，树投影显示 `pending_repair`。新源码的执行循环在原任务静止后追加 `repair_dependencies` 事件，退回受影响节点的祖先，再接入依赖当前且父评审合格的后续分支；多条可用分支继续由 Policy 选择。`invalidated` 表示依赖过期，不表示科学拒绝或预算耗尽；旧记录和费用保留。只读查看不会执行修复，`unknown` 不会因回退而解除。当前 Plan 的导航始终可见，科学回退仍需其有效独立依据。

修复代码不会重启已经结束的 run。若旧 run 曾因路径不可达以 `inconclusive` 结束，应保存旧结论，核对原累计预算、未知责任、材料及 Review 绑定，按授权和现有恢复入口承接后续执行；不得直接改写终态、清除费用或重发原操作。已达到 `plan_reviewed` 的 run 继续进入准备阶段时，也需要匹配准备范围的正式授权和资源绑定，Plan 通过不等于实现或真实实验通过。

对仍存在精确依赖修复证明的历史 `completed/inconclusive`，使用原 `technical-recovery-preview`。`recovery_kind=terminal_route_continuation` 表示 apply 创建暂停的后继，不恢复旧 run；返回 `successor_execution_id`、新 Policy 身份和控制 revision。按原 preview ID/control revision 调用 `technical-recover` 后，再显式 resume 该后继。读取和 apply 均不调用模型，重复 apply 返回原回执，原 Topic 预算与历史费用不变。预检过期时重新查看，不得通过新建研究轮丢弃已评审成果或刷新纠错次数。

准备工具必须匹配当前路径、原mandate的精确合格Plan和资源授权。`research_preparation` 不能调用正式实验或分析subject执行。首条完成后仅允许原结果/Gate的只读核验，不能继续准备派发。当前默认工作仍是离线实现验收，真实Topic、预算和资源调用需后续单独授权。


### 批次操作与恢复（P333-X94）

工作台“批次”页显式勾选Topic，选择到计划评审完成或到准备完成的执行profile，设置静态额度和最大活跃数。共享资源预览不建registry、不写Topic、不发调用；可修改明确账号/资源的容量，创建时冻结清单。每项可暂停、继续或停止，终态保存交付物与未探索候选。GET列表和详情不启动任务；app启动只恢复已存在的显式batch队列，不扫描旧run加入。批次调用正式启动检查；普通start/resume不能绕过批次名额。

registry固定在data root的 `batch-registry.db`；缺失原registry不创建替代账本。未知模型/Effect仍归原R2操作，暂停或移除进程不证明未发送。保存raw的reconciliation仍可本地执行，但该恢复execution不能发送新模型或效果。不得修改静态清单、换身份或调高Topic预算来逃逸原责任；真实科研批次须另外授权。

本次性能验收使用9.2MB合成历史库，经实际HTTP路由对比。5个原接口响应hash一致、数据库零写；工作台接口中位1.513→0.353秒，SQL 56,957→4,198，版本详情0.169→0.010秒。该结果是固定数据的本地工程测量，不是当前历史课题已恢复或真实工作台已部署的证明。


X95之前的真实工作台重新加载检查：2026-10-27用户授权后在原端口8781加载新代码，历史课题仍暂停。当时1.15GB实际库主视图单请求8.66秒（并发检查15–23秒），课题列表1.59秒，响应仍含13.8MB历史数据；后续X95已替换该首屏包，结果见下节。此测量与9.2MB固定fixture分开报告。运行列表批量读取job摘要，费用只读取金额/归属列；工作台跳过不返回的Policy搜索审计，真正Policy及完成Gate默认保留完整核验。当前任务页头优先其execution_id，避免把旧completed执行显示为当前状态。


### 按需读取历史（P333-X95）

概览只读取当前任务首屏。使用“完整研究历史”按类分页，再打开精确原记录；实验、资源补充、研究树、原子证据和运行配置均在进入对应页面或明确展开后读取。历史详情默认不展开整包，超大字段可翻页或下载完整JSON。旧完整状态可通过“完整研究状态（按需）”读取，属于较大的诊断请求。

实时预算、控制、当前资格与未解决责任没有跨请求缓存。历史已关闭失败不在首屏重载原request/raw，尚未结束的原消费者仍走原恢复核验。当前课题继续保持暂停，本轮仅页面读取和固定测试，真实科研另行授权。


X95真实库验收：当前首屏81986字节，较旧13795129字节减少99.4057%；当前任务/资格/预算与完整视图一致。耗时不是固定值：热读曾为3.93–4.72秒，最后单请求序列为9.68–10.76秒，并发详情读取更慢。当前仍需执行实时资格读取，不能以小fixture速度代替真实库结果。大历史字段按64Ki文本显示页和完整JSON下载读取。

### X108 本地恢复的轮次绑定

output-recover 从原 operation 的 execution 读取并冻结 round_id，提交前检查该轮次仍活跃；不借用另一个 active round。已保存的无轮次失败恢复 execution 保留，修复后使用新的显式幂等键。2026-10-29 的实际首次入口失败与后续 19 项定向补验分别保存于 data_root/topic-core-round-20261028/new-round/json-closer-recovery/。

### X109 通用决策证明与来源准入

来源准入也消费通用的冻结selected证明，不能把该证明限定成search/conclusion；检索完成统计仍由自己的action过滤限制。当前run、租约、父任务、目标hit及批准动作的来源入口检查保持。实际来源拒绝、12项原权限检查与当前轮次live-mode固定HTTP正反检查分别保留于data_root/topic-core-round-20261028/new-round/external-source-authorization/。

### X141：统一开发批次

用 `edara-bench ideabench-comparison-prepare --batch OLD_FROZEN --output NEW_FROZEN --ordinals ... --prior-consumed-microusd N --total-cap-microusd N` 固定旧开发子集与既有占款；该命令不启动模型调用。原公开材料逐值保留，参考答案仅在 private 评测目录。六题批次的 Policy 采用已核查的 `goal-context/v2`；新历史提示 v3/v4 在固定归责状态上仍选择与上游冲突的下游修订，作为未通过的候选保留，不由版本号推定更优。其余配置选择 `scope-calibration/v2`、`stage-rubrics/v4` 和 `benchmark_output_guidance_version=concise-hypothesis/v1`，在相应校准与工程验证通过后冻结。各版本提示和失败证据保留；不把提示修改本身宣称为行为改善。

冻结时先通过 `case_config` 补齐每题的原生协议、来源边界和定向检索能力，再保存实际配置。不能把缺少 Policy 协议的公共配置提前标为 `execution-config/v1`；此类部分冻结配置会在入口拒绝，不能通过运行中补参数修复历史请求。若准备错误导致批次封存，新批次从原输入开始，旧失败与费用单独保留；每题可配置更低的正预算，但不能超过原 7 美元上限，旧尝试占款须先从该题的新额度扣除。使用同一项目累计账目核对总上限，不把新目录视为预算重置。

`ideabench-direct --case PUBLIC_CASE --root DIRECT_ROOT --profile PROFILE --source-revision COMMIT` 每题只进行一个逻辑生成请求，默认上限 1 美元，保留无效与 unknown，不科学重采样；完成结果可无凭据重放。两组各用独立输出目录，再分别 `ideabench-freeze-evaluation --arm system|direct`。新版评测预算来自冻结清单；默认 GPT-4o 与显式替代模型选择规则不变。

批次源码与配置先冻结；长任务使用具名 tmux 并保存日志、工作目录和恢复命令。未知占款计入总额；仅既定恢复机制可续跑。需要源码/准则改动时停止新题派发，封存旧批次后建立新版本，不混合统计。

后续用户已授权在确认通用缺陷后修复并尝试接续，安全接续不合适时可封存当前题并推进下一题。兼容消费者修复沿已有原生恢复路径记录实际源码分段；科学提示或 rubrics 变更必须显式冻结、接入并重评受影响内容，不能覆盖旧配置或将旧拒绝改为通过。旧题、修复后接续和新题的版本分别记录，不能继续称为单一冻结版本的六题验证。`stage-rubrics/v5` 是未来阶段时限的指导修正；行为效果须从新的真实评审判断，离线集成测试不代替该证据。

补证后父版本重新评审可能改变继承义务，使已保存的子稿成为 `stale`。自动路由应先让 Policy 选择修订并重新绑定子稿，不能反复强制送审旧稿。本次路由修复经过固定判例和已停止真实记录的只读检查，随后纳入新冻结的执行源码分段；未恢复已停止题。报告必须区分修复存在、实际采用以及实际触发该分支的证据。

章节选择因目录 ID 内多余空白而失败时，先核对原始选择、冻结目录和读取上限；只有唯一的精确空白映射才可走 `output-source-section-identity/v1`。先在只读来源的私有副本验证原消费者及免费重放，证明旧响应、失败、预算和配置保持，再冻结新的源码执行分段并沿原身份恢复。无效纠正回包仍保留，不能提取其中猜测的答案、扩充目录或重置纠正次数。

恢复验证还应覆盖外层 Policy 的待处理输出预览及原生接续，直到下一次新调用的派发边界；局部消费者通过不代表整个恢复入口可达。原回复可免费解释时，旧的无效纠正不应导致预览再次读取其不可解析结果来报价。

监督脚本的新恢复控制身份须包含执行分段和目标控制版本。不同请求不能复用旧的幂等 key；原生 R2 拒绝冲突时保留拒绝记录，用明确的新控制命令表达新请求，不改旧回执、配置、累计预算或科学判断。终态汇总前完成一次冻结材料、精确导出、保存响应重放及费用的离线审计；重放禁用网络，并核对原数据库和费用不变。

### Admission and evidence-review speedup

For strictly serial scientific work, set both `aiib-run-batch --max-active 1 --max-admitted 1`. Worker capacity alone permits another Topic to enter while the first waits for an account. Ordinary pauses and unanswered research questions remain resumable and are not automatically sealed. Only the native control/answer APIs may continue the original identity; sealed runs stay sealed.

AIIB shutdown reuses an already requested native stop rather than submitting the same idempotency key with a new reason or revision. Fence every affected Topic before publishing outcomes, then drain the original worker identities in a `finally` path even when sealing or observation fails. Observation errors are reported; they do not abandon an HTTP response. A dead process is not evidence of zero cost: an uncaptured sent request retains its operation and full hold and is never blindly resent. A captured context rejection may use the existing bounded capacity-recovery protocol; its `output_correction` call kind alone does not indicate format repair or an engineering stop. Inspect the frozen protocol before intervening.

Snapshots report admitted Topics separately from active workers, shared-account blockers, scientific version counts and recent R2 dispatch-to-raw-capture durations. These durations exclude account queueing but include local transport overhead; receipt activity is recorded as `case_activity`, not evidence that a Plan advanced. Unknown retains its original hold and cannot be resent.

New-source arrivals do not change a prepared Critic batch. Structural corrections retain each valid judgment; exhausting the two correction slots remains a recorded engineering failure, not a scientific rejection. Source repair progress describes dependency changes only, not scientific acceptance. Changes require a new frozen run; do not hot-patch or migrate a sealed benchmark identity.

When a query retry returns after a frozen source screen, inspect `deferred_candidates` separately from screened dispositions. Do not replay the paid screen or mark the new sources irrelevant. The preserved sources are available for subsequent scoped research; pending material cannot be presented as an empty search result.

If a frozen batch cannot safely continue under repaired source bindings, preserve its failure, responses and expenses and prepare a fresh batch. Set the existing `budget_microusd` to the original Topic allowance minus all earlier expenses and holds attributable to the same authorized work. Validate the native allocation before bootstrap; other Topics retain their own allowances. A new run identity is not new spending permission.

批次终态读取复用只作用于单次 SQLite 快照，不跨轮缓存。若只读状态明显慢于原执行，应分别记录模型在途、worker、等待票据和状态核验耗时；不能凭等待时长释放票据或重发请求。更换协调源码仍先原生暂停、排空并保存证明，封存成员不续跑。

## Native benchmark startup correction (P333-X161)

New benchmark runs may explicitly freeze `research_tree: {"protocol":"priority-dfs/v1","completion_target":"plan_delivered"}`; omission retains `plan_reviewed`. The benchmark also freezes `final_plan_review_required: true`; its owning research tree retains this constraint across recovery. Closing offers the exact final Plan's independent Review before conclusion, including when its upstream chain remains unqualified. This replaces the benchmark's hardcoded strict target, without rewriting prior attempts, failures, raw responses or costs. The official qualified benchmark export still requires the strict eligible terminal; restricted delivery is reported with native delivery artifacts and original Review.

Opening a new round preserves the explicit v1/v2 action set. A same-scope mandate with missing comparison authority or a different portfolio fails with `mandate_requirement_conflict` before paid Policy dispatch. Do not patch a historical mandate to resume it.

For small material extraction, freeze a separate `supplement_admission_model_config`: retain the original model, family and thinking parameters, set `max_output_tokens` and `parameters.max_tokens` to 32768, `timeout_seconds` to 300, and omit `capacity_policy`. `coverage_model_config` alone does not configure the admission atomizer. Complex authors and formal Reviewers keep their own profiles. For new authorized pure-model recovery, freeze the existing `model-transport-recovery/v1` policy with at most four total attempts and `retry_closed_unknown: true`; R2 still requires closed-transfer proof, the same operation identity and remaining budget. Old unknown holds are retained, not inherited as new retry authority.

## Final Review routing alias recovery (P333-X163)

Plan Review `repair_routing.blockers[*].conflict_refs` uses the same exact frozen packet directory as other Review reference fields. New contracts declare this position. For legacy contracts missing it, the existing local output projection verifies the original packet catalog and contract alias binding, then expands only exact full aliases through `output-plan-routing-references/v1`. Every verdict, reason, action, responsible version and required change remains unchanged. Foreign aliases and changed packet bindings stay blocked. Use the original `output-recovery-preview` / `output-recover` and original Review recovery/resume; no new opinion or correction slot is granted. Already rejected correction requests, captured HTTP errors and billing-unknown holds remain in the original ledger.

Historical field-repair request protocols keep their original normalization (P333-X164); a later local routing projection does not change their original repair fields, schemas, request hashes or retained HTTP-rejection holds. A failed execution with an exact frozen `budget-reserve/v1` closeout event may use `preview_scientific` only for a `source_revision` repair without fabricating a human answer. The existing successor retains the closeout event hash and only the lower remaining Topic/parent balance. Rebinding appends a new closeout event and preserves the failed predecessor. This exception does not restart user-stopped work, change scope/guidance/models or create another correction allowance.

An R1 Review recovered from captured output can complete while its old Policy wrapper stays blocked. Route-boundary checks may recognize only the unique descendant Review for the wrapper's exact target and round, after independent completion; they do not rewrite the wrapper or excuse an unfinished/unrelated Review. Source-only continuations also retain the already-supported `public-supplement/v2` input binding.


### r22 follow-up validation controls

For a new supervised validation, retain startup-contract/v2, research-design/v1 and candidate-comparison/v2; add `idea_portfolio.supervision_protocol="bounded-design/v1"`. Freeze `control_cost_policy={"protocol":"control-cost/v1","limit_microusd":1500000}` inside the $7 topic allocation, retaining the existing $2.50 closing reserve. It is a pilot limit, not a measured optimal ratio. Startup receives the same control-cost policy before any planning call. Policy CLI bootstrap/run accept --control-cost-policy JSON_FILE; run also accepts --validation-checkpoints JSON_FILE. HTTP/runtime configuration and resumed executions use the same validators and R2 claim checks.

Freeze `validation_checkpoints={"protocol":"research-validation/v1","phases":["startup_audited","first_idea_reviewed","final_plan_reviewed"]}`. Inspect original inputs, proposed scope, provenance and startup Audit before accepting the first checkpoint; compare source claims and scientific findings at the second; verify complete dependencies, final Review and unfulfilled duties at the third. Explicit native `edara-policy run --workspace WORKSPACE --resume RUN_ID --execute --allow-new-version --budget-microusd 7000000` resumes the same frozen execution after inspection. It is not a fresh startup or a budget grant. If the supervising agent is offline, leave the checkpoint paused.

Bounded-design faults pause via native control and retain original responses/holds. Scientific negatives remain scientific negatives. A diagnostic pause requires inspecting the original outcomes and a concrete new remedial basis; do not repeatedly resume unchanged inputs. Unknown and queued/inflight work retain native transport, timeout and recovery rules. Supervision is not a wall-clock kill switch. Limit violations report boundary=control-cost/v1 and preserve liabilities.

Do not hot-edit source or configuration during live validation. Save lightweight read-only snapshots once per minute; normal progress needs no repeated Codex analysis. If scope still expands or another repair misses its intended behavior, pause/drain, retain evidence, diagnose the common mechanism and relevant consumers, and investigate official documentation or primary implementations where needed before a new freeze. Stage completeness, scientific eligibility and novelty evidence are reported separately. Offline validation never authorizes paid launch.

Optional `dispatch_deadline_epoch` freezes a positive finite UTC epoch. Native R2 checks it before reserving every new attempt, including correction and transport recovery. Captured raw remains consumable after expiry. Benchmark bootstrap inherits the same deadline; omission preserves historical behavior. Campaign watchdogs use native pause and retain all holds.

Startup requirement provenance uses one original-input directory for Planner and validation, including supplied background reference identities. Backgrounds may ground research focus but cannot be promoted to user requirements. r23 exposed this producer/consumer mismatch before startup Audit; original outputs and costs are retained.

Provenance may retain additional scope:LABEL clauses, alongside mandatory scope/question/validation coverage. Unknown question/validation identifiers remain rejected; additional scope annotations do not create scientific duties. Missing and unexpected keys are reported explicitly. r24 output motivated this boundary; its original failure is preserved.

Novelty-search offers consume the shared Topic query contract as well as the lineage allowance. An exhausted Topic query budget disables both ordinary and novelty search before paid Policy selection; source hits and other legal actions remain available. r25 exposed the prior menu/consumer mismatch; original failed selections and expenses remain.

The provenance directory names original background context source_context, matching the actual Planner wire field; only listed identities and declared duty keys are accepted. User-constraint namespaces are reserved. Invalid references report the allowed catalog for bounded revision. r26 preserved the prior mismatch and its cost.

Design-author handoff branches use the existing schema union builder to hoist nested definitions and rewrite local references. Active-path author engineering failures, like mandatory Review failures, pause before auxiliary material work. r27 exposed both defects; its original Review, failed revision and subsequent evidence assessment remain retained.

New validation may explicitly freeze scope_audit_protocol=minimal-scope-audit/v1. Startup Audit then emits scope_checks for separable dimensions of scope, required questions and validation duties, citing the original input/duty directory. Program checks coverage, references and contradictory approval of optional required dimensions; the independent auditor still judges scientific necessity. Planner screening criteria and expanded commitments cannot justify additional mandatory dimensions. The existing bounded startup revision consumes a revise verdict. Omission preserves historical startup-audit/v1 wire and parsing. r28 was held at its checkpoint despite an approve verdict because its calibration/acquisition-shift requirements were unsupported.
