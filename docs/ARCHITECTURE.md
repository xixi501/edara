# 架构与制品契约

> 状态：P4b。本文描述**当前可运行骨架**、**P1/P2/P3/P4a/P4b 本地切片**与**P4c 起的目标架构**，三者明确区分；未实现的目标不会写成当前能力。路线见 [plan](plan.md)，关键文件/决策见 [CONTEXT](CONTEXT.md)，P4a 交接见 [phase4a](handoffs/phase4a.md)。

## 1. 当前可运行骨架

旧 `edara-framework` 入口已删除，旧代码/测试由 tag 保留。当前入口是：

```text
edara-p1a  → 单篇证据
edara-p1b  → gap/idea/Critic/Brief
edara-p2   → 5 篇跨论文图/Method
edara-p3   → Proposal + 14 Rubrics
edara-p4a  → rubric evolution（sandbox）
edara-p4b  → baseline / multi-topic
edara-bench→ AI Idea Bench public row
edara-ui   → 只读流程台 + Proposal HITL
```

旧运行链（仅历史，tag 可恢复）：

```text
旧 cli.py（tag 恢复）
→ 旧 runtime/host.py
→ 旧 storage/science_repository.py
```

当前 P1–P4b/UI 不依赖旧 `storage/science_repository`；旧路径由 tag
`archive/pre-legacy-retirement-20261020` 保留。

LangGraph 当前用于 control/task 的 checkpoint、thread 与 interrupt；LangChain 用于 task 内的模型/工具循环。真实 phase4 run 绑定 M3 `a5340ca…`，已暂停归档；M4 `bed62bdc…` 已在 maintenance-04 安装/离线验证，未激活。

P1a 的独立入口是 `edara-p1a`（`src/edara/framework/p1a/`）：本地 ingest → Atomizer → Linker → `rule-source-fidelity/v1` → Evidence Map；使用独立 `research.db`，不经过 LangGraph，不写旧 run。它已通过 fake golden slice、LERF PDF fake run 和 live 03（3 atom + 2 statement / 4 relation / 7,217 微美元）；仍不是生产入口，Reviewer 只是 source-fidelity gate。

P1b 在同一个 `research.db` 上追加 `GapFinder → NearestWork → Ideator → Critic → compare/promote/prune → Decision Brief`，使用独立 `jobs.phase=p1b` 预算和 statepoints；live 03 已产出 2 gaps / 10 nearest-work / 2 branches / 2 idea + 4 edge reviews / 1 promoted / 1 pruned / 1 latest brief，花费 8,162 微美元。

Scout v1 是独立入口 `edara-scout`：topic → 查询计划 → arXiv metadata → 去重/relevance → `scout_queries/scout_hits/reference_uses`；只产出 reference，不下载 PDF、不 atomize、不写 evidence。真实试跑 code topic：3 queries / 4 hits / 2 references / 2 rejected / 0 evidence，0 模型费用。UI `References` 页明确标注 reference-only。

P2 supplement（FF-02）保留 corpus/evidence，把旧 P2 派生对象写入 `p2_derived_archive` 后从空派生表重建；旧 P3 Proposal 不动。当前只做 fake 验证，且是派生图全量重建，不是 targeted stale。

P2 在本地五篇语料上追加 `canonical mechanism/condition → cross-paper edges → 3 gaps → 3 ideas → P2 Critic → merge/promote/prune → Method/Validation Plan → P2 Decision Brief`；live 产出 27 evidence / 8 mechanisms / 6 cross-edges / 1 method，花费 78,491 微美元。P2 本地 gate 达到（带限制）。

P3 在同一 P2 workspace 上追加 `Editor → Final Reviewer → Proposal.md/json`，产出 12 claims/6 evidence 的中文 Proposal，14 Rubrics 全部评分，花费 14,144 微美元。P4a 用 6 个合成变体和独立 judge 验证 v2/v3：v2 因 overclaim 退步被拒绝；v3 无回归并改进 no_evidence/no_unknowns/overclaim，sandbox 激活，default 保持 v1。P3/P4a 都只验证可读性/可追溯性，不验证科学有效性。

**当前已知问题**（详见 CONTEXT/plan）：

- 提取任务覆盖 10 篇文档，产生 1,304 reads / 2.49MB 单请求；
- 6 条 relation 缺 mapping 导致 9 atom + 8 statement 整单回滚；
- M3 的 Policy view 没有 `current_execution_failures`，Policy7 看不到新失败；
- 12 条消息摘要 + 5 条纠错 lane + 逐案 maintenance guard；
- 两套执行语义（sync 测试栈 + host 主路径）；
- ProblemAnchor 在 run 创建时由 topic 模板写入，之后 problem 值不变；
- test-catalog/feature-registry 与当前树不一致。

这些是 P0/P1 要收敛的对象，不是当前能力证明。

## 2. 目标架构（P1 起）

```text
Frame
  → Scout（检索/获取/解析 + PaperOutline）
  → Atomizer（按 section 提取 atom/statement + exact quote）
  → Linker（supports/contradicts/bounds/extends；边带条件/quote）
  → GapFinder（图上的结构 motif）
  → NearestWork（gap/idea 的最近邻检索）
  → Ideator（2–3 个方向：operator + 预测 + 反例）
  → Critic（独立评审）
  → Designer（Method/ValidationPlan）
  → Editor（装配 Proposal）
  → Final Reviewer（终审）
```

Policy 在链外选择下一步，可回退/循环；runtime 是薄 job queue，不以 LangGraph 为核心。

### 2.1 组件职责

| 组件 | 职责 | 不做 |
|---|---|---|
| **Policy** | 根据紧凑状态选择 `intent + target`；事件驱动 | 不直接调工具；不替 Reviewer 做科学接受 |
| **Scout** | 检索、筛选、获取、解析、PaperOutline | 不产科学 claim |
| **Atomizer** | 按 section 读取；产出 atom/statement + exact quote | 不审批；不做 coverage 记账 |
| **Linker** | 构建证据边；端点/条件/quote 绑定 | 不发明关系；不替作者补证据 |
| **GapFinder** | 查询 gap motifs；产出 Gap | 不写 Proposal；不判 novelty |
| **NearestWork** | 检索最近邻；产出共同点/差异/引用 | 不替代 Critic 判断 |
| **Ideator** | gap 子图 + operator → 2–3 idea | 不把新组合写成已证实 |
| **Critic** | 独立评审 atom/edge/idea；逐项 finding | 不看作者对话/摘要 |
| **Designer** | 选中 idea → Method/ValidationPlan | 不重新定义问题 |
| **Editor** | 装配 Proposal/证据表 | 不新增 claim |
| **Final Reviewer** | Proposal 终审 | 不降低来源/预算/Review 边界 |

### 2.2 证据图

- 节点：Paper / Span / Atom / Statement / Mechanism / Condition / Gap / Idea / Review。
- 边：supports / contradicts / bounds / extends / requires / enables / alternative_to / tested_by / derived_from / combines。
- Condition 是一等节点（task/dataset/scale/supervision/metric）；Mechanism 跨论文 canonical。
- 图是 atom/statement/relation/review 的**派生索引**，带 artifact 外键，可重建；权威仍是 artifact。
- Gap motifs：conflict / unexplored_condition / missing_bridge / isolated_mechanism / baseline_gap / measurement_gap / boundary_gap / transfer_gap / assumption_gap。

### 2.3 压缩与 Review

- Evidence Store 无损：PDF/section/span/exact quote/hash。
- Evidence Card 抽取式：claim + exact quotes + conditions + limitations + source；无 quote 不能 admitted。
- Working Context 有损：3–8 card + 1-hop graph + current failure + schema；只压缩状态/回执，不压缩 source。
- claim 级来源硬 Gate；覆盖/充分性软 Gate；允许 `accepted_with_limits` / `insufficient`。
- 每 claim 最多 1 次修订 + 1 次复审；`insufficient` 不能当 accepted；Reviewer 拒绝必须引用 quote/span。

### 2.4 方向树

- 证据全局累积；Search/Atomize/Link 是工作面，不是竞争分支。
- Gap/Idea/Method 用 Branch；Branch 有 parent/status/budget/statepoint。
- 状态：open/active/succeeded/failed/pruned/merged/stale/blocked。
- 操作：spawn/advance/compare/promote/prune/merge/rollback/stop。
- 回退只移动 active 指针到祖先 statepoint；子分支 artifacts/费用/unknown 保留，标记 stale/pruned；不删除、不覆盖。
- best-first/beam；breadth 2–3、depth 2–3；每分支预算；先不上 MCTS。
- merge 冲突不能静默合并；Critic/Reviewer 出 `merge_conflict`。

### 2.5 Runtime

- `jobs`：queued/running/done/failed/blocked；lease + input hash；崩溃后 lease 过期 + 幂等提交。
- `calls`：request/response/cost/phase；not_sent/unknown/settled；与 artifact 提交同事务。
- `decisions`：observation hash、action space、intent/target、branch_id、rationale、cost。
- `statepoints`：分支执行位置。
- 单进程、单 writer、SQLite WAL；P1 并发 2，P2 并发 4。
- 部分提交：有效对象先入库；缺陷记 finding；不回滚整单。

## 3. 状态与权威

| 权威状态 | 保存内容 |
|---|---|
| 执行 | `jobs`、`statepoints`、`calls`；lease/幂等 |
| 科研事实 | `atoms/statements/relations/reviews`；artifact hash + source refs |
| 调用与费用 | `calls`：request/response/attempt/phase/cost/unknown |
| 方向 | `branches`、`branch_artifacts`、`branch_budgets`、`branch_decisions` |
| 图 | `graph_nodes/edges` 派生索引，可重建 |
| 决策 | `decisions`：observation hash、action space、intent/target、rationale |
| 审计 | `events`、handoff、manifest |

硬边界：

- unknown 不盲重发；not_sent 有界重试；预算/费用不改写；
- 科学接受只能由独立 Review 产生；数量/作者自评不能提升；
- 原始来源、解析身份、span/quote/hash 保留；
- 旧 run、旧响应、旧失败、旧费用只读；
- 不热改冻结包；不隐藏网络；凭据只从环境变量读取。

## 4. 当前到目标的迁移

| 当前 | 目标 | 阶段 |
|---|---|---|
| `runtime/host.py` + LangGraph control/task | 薄 job runner + Policy loop（P1a 已落 `p1a/runner.py`） | P1/P2/P3/P4a/P4b + UI-1（fake/live 切片已通过，带限制） |
| `science_repository` 全量 task package | 按 paper/section 的 bounded package（P1a 按 section） | P1a（已落） |
| `science_submission` 全或无 | partial admission + Evidence Card（P1a 已落） | P1a（已落） |
| 5 条反馈 lane + 逐案 guard | 一张 recovery 表 | P2 |
| `ProblemAnchor` 静态模板 | Frame + 证据驱动 problem（或显式 provided） | P1b/P2 |
| 19 CLI 命令 | 9 命令 | P2/P3 |
| test-catalog/registry 旧状态 | current/historical 分层 | P0/P2 |

## 5. 与历史文档的关系

旧架构、旧逐功能沿革和旧运行说明保存在 Git 固定版本与 [历史索引](history/README.md)；旧验收只绑定其原源码，不控制当前执行策略。当前权威文档为 [plan](plan.md)、本文件、[CONTEXT](CONTEXT.md)、[OPERATIONS](OPERATIONS.md)。
