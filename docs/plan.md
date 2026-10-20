# E-DARA 分阶段计划：Policy 指挥官 + 证据链 + 方向树

> 状态：计划对账完成（§2.1）；P0/P1/P2 已验收；P3 可读 Proposal + 14-Rubric gate 达到（带限制）；P4a 完成（v3 sandbox）；P4b 单 topic 8/9；3-topic 2 positive / 1 inconclusive；人工盲评 deferred；UI-1 只读流程台 + UI-2 Proposal HITL + UI-3 Comparison + UI-2b Rubric approval + Scout v1 reference/admission 完成；row-6215 完整真实流程 + auto-supplement + P3 v4 完成；v4 为当前正式版本；P4c/P5 未启动。multi-topic harness 与 AI Idea Bench row adapter 已实现；已实跑 3 个 topic，row-6215 待跑。本文件是当前唯一路线图；关键文件、决策记录和当前状态见 [CONTEXT](CONTEXT.md)，可执行清单见 [TASKS](TASKS.md)，阶段交接见 `docs/handoffs/`。
>
> 历史路线图、旧交接和旧验收仍保存在 Git 与 [历史索引](history/README.md)，不再作为当前执行依据。

## 1. 目标与边界

目标是一个**可恢复、可回溯的 autoresearch agent**：

- Policy 根据当前科研状态选择下一步；
- 专家 subagents 执行搜索、原子拆解、证据链、gap、idea、Method/Plan、Proposal；
- 证据链是全局、累积、可查询的；
- 方向树是局部、竞争、可回退的；
- 所有科学 claim 绑定 exact quote/span；Review 独立；
- 预算、unknown、费用和审查历史不被改写。

首个可用交付是 **Evidence Map + Decision Brief**，不是“一次生成完整 Proposal”。Proposal 是后续阶段。

当前 phase4 run `4ee7e52b4ead42db8059459cb82c0a3c` 已暂停保全，按 P0 归档；不再 resume、不再开维护包。旧 run、旧响应、旧费用、旧 unknown 和旧 manifest 保持只读。

## 2. 锁定取舍

| 项 | 决定 |
|---|---|
| 科研链 | 搜索 → 原子拆解 → 证据链 → gap → 2–3 idea → 独立评审 → Method/Plan → Proposal |
| 首个交付 | Evidence Map + Decision Brief；Proposal 在 P3 |
| Runtime | 不再以 LangGraph 为核心；P1 新薄 job runner；LangChain 暂留 subagent 内 |
| Policy | 科研指挥官；高层 intent + target；事件驱动 |
| 子 agent | Scout / Atomizer / **独立 Linker** / **GapFinder 与 Ideator 分开** / Critic / Designer / **Editor + Final Reviewer** |
| 证据结构 | claim 级属性图 + Condition 节点；canonical Mechanism；图是派生视图 |
| 压缩 | **抽取式 Evidence Card**；exact quote + conditions + limitations；不做 source 抽象摘要 |
| Review | claim 级来源硬 Gate；覆盖/充分性软 Gate；允许 `accepted_with_limits` / `insufficient` |
| 多方向 | **证据全局 + 方向树**；best-first/beam；statepoint 回退，保留历史 |
| 新颖性 | 每个 gap/idea 前独立 NearestWork job；没有 nearest-work 不能 promote |
| 科研价值验收 | 按用户选择：P3 只做可读性/可追溯性验收；不宣称科学有效性；人工盲评/baseline 放 P4 可选 |
| 文档 | P0 先清理旧文档，并维护 `plan` / `CONTEXT` / `TASKS` 三份主文档 |
| 交接 | 正式阶段快照 + 验收门槛；上一阶段未验收，不进入下一阶段 |

## 2.1 计划对账（2026-10-20）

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

### 当前停止条件

- 不再新增 topic（除非用户重新授权）；
- UI 冻结在“可用”版本，只修真实 bug；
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

Review 规则：

| code | 性质 | 处理 |
|---|---|---|
| `quote_missing` / `quote_not_support` / `source_unauthorized` | blocking | 该 claim rejected |
| `condition_unknown` / `limitation_missing` | non-blocking | accepted_with_limits |
| `coverage_gap` / `baseline_missing` | non-blocking | gap/finding |
| `insufficient_context` | 非科学负评 | 补 quote/read_section；不重开 task |
| `insufficient_repeat` | 停止 | 保留 open issue，不再循环 |

每 claim 最多 1 次修订 + 1 次复审；`insufficient` 不能当 accepted。Reviewer 看 quote + 前后 chunk + paper outline，可按需 `read_section`；不看作者摘要。

### 3.4 方向树

- 证据全局累积；Search/Atomize/Link 不是竞争分支，失败 scout 不删除论文。
- Gap/Idea/Method 用 branch；`Branch` 有 parent、status、budget、statepoint。
- 状态：`open/active/succeeded/failed/pruned/merged/stale/blocked`。
- 操作：spawn / advance / compare / promote / prune / merge / rollback / stop。
- 回退：active 指针移到祖先 statepoint；子分支 artifacts/费用/unknown 保留，标记 stale/pruned；不删除、不覆盖。
- best-first/beam：breadth 2–3、depth 2–3；每分支预算；全局 cap；先不上 MCTS。
- merge 冲突不能静默合并；Critic/Reviewer 出 `merge_conflict`，Policy 决定保留/新分支。

### 3.5 Runtime

- `jobs`：queued/running/done/failed/blocked；lease + input hash；崩溃后 lease 过期 + 幂等提交。
- `calls`：request/response/cost/phase；not_sent/unknown/settled；与 artifact 提交同事务。
- `decisions`：observation hash、action space、intent/target、branch_id、rationale、cost。
- `statepoints`：分支执行位置。
- 单进程、单 writer、SQLite WAL；P1 并发 2，P2 并发 4。
- 部分提交：有效 atom/statement 先入库；缺 relation/mapping/coverage 记 finding；不回滚整单。

## 4. 阶段计划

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
