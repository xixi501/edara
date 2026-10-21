# E-DARA 上下文与决策记录

> 本文件保存**关键文件、架构、不变量、术语和决策记录**，供后续对话/工程接手时快速恢复上下文。当前路线见 [plan](plan.md)，任务清单见 [TASKS](TASKS.md)，阶段交接见 `docs/handoffs/`。

## 1. 当前状态（P4b）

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
| 当前真实 run | `4ee7e52b4ead42db8059459cb82c0a3c`，campaign `phase4-proposal-validation-20261019-01` |
| run 状态 | `paused=true`、`stopped=false`；P0 归档，不再 resume |
| 真实 run 源码 | M3 `a5340ca78acbfd0df77ea35ee3dd86ba57b1661cb4ad400f81d249558c48d6b7` |
| M4 准备 | `bed62bdc...` / `f1bba4e`，maintenance-04 已安装/离线验证，**未激活到 run** |
| 正式 science 制品 | 0 |
| 独立 Review / 候选 / Proposal | 0 / 0 / 0；仅 1 个初始 `problem_anchor` |
| 读集记录 | 1,304 |
| 模型调用 operation | 284（attempts 292） |
| 摘要 operation | 202（attempts 209） |
| 已结算 / unknown 预留 | 3,555,788 / 477,771 微美元 |
| 当前测试 | 207 个测试文件、约 1,348 个 `test_` 函数/参数化用例（P4b multi-topic + bench 后） |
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

### 3.1 当前仍可参考的既有实现

| 文件 | 作用 | 备注 |
|---|---|---|
| `src/edara/framework/runtime/host.py` | 当前 live 并发/唤醒 | P1 起由薄 runner 替代 |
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
| `src/edara/framework/ui/server.py` | 只读 FastAPI；workspace/API/静态页面 |
| `src/edara/framework/ui/static/` | 6 页面原生 JS 控制台 + Human review |
| `tests/framework/test_ui_server.py` | 7 个 UI tests（HITL/审计/comparison/rubrics/references） |
| `docs/handoffs/system-cleanup.md` | 计划对账/provider 兼容/legacy audit |
| `docs/handoffs/full-flow-row-6215.md` | Scout→admission→6/7-paper→P3 v4→P4b 闭环 |
| `docs/handoffs/current-v4.md` | 当前正式版本 v4；停止 v5 |
| `src/edara/framework/p2/incremental.py` | P2 派生图受控重建；旧 P3 Proposal 不动 |
| `src/edara/framework/p2/supplement.py` | Policy 触发的一次补证：reference→admission→retarget |
| `src/edara/framework/scout/query.py` | 短查询规划；避免长标题 OR 噪声 |
| `src/edara/framework/scout/sources.py` | OpenAlex/Crossref/Semantic Scholar metadata client |
| `src/edara/framework/p3/agents.py` | Final Reviewer 过滤未知 criterion 占位（provider normalization） |
| `src/edara/framework/policy/state.py` | 只读 mission state inspector |
| `src/edara/framework/policy/loop.py` | DeepSeek PolicyLoop + GLM 高风险审计 |
| `src/edara/framework/p2/quarantine.py` | out-of-scope paper 审计隔离 |
| `evaluation/manifests/current-capabilities-v1.json` | 当前能力清单；旧 feature registry 仅历史 |
| `tests/framework/test_p4b_baseline.py` | 4 个 P4b tests |
| `tests/framework/test_bench_adapter.py` | 7 个 bench adapter tests |

### 3.7 计划新增（P4c）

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

1. **admission ≠ acceptance**：来源/schema/引用/预算有效只产生 `admitted`；科学接受只能由匹配 hash 的 Review 产生。
2. **claim 必须有 exact quote/span**；没有 quote 不能 admitted。
3. **不做 source 抽象摘要**；上下文压缩只做抽取式 Evidence Card + 导航 outline。
4. **图是派生视图**：`atoms/statements/relations/reviews` 是权威；`graph_nodes/edges` 可重建。
5. **Condition 是一等节点**；`conflict` 必须条件可比，否则记 `bounds`。
6. **Mechanism canonical**；论文内 atom 是实例；合并/别名需 Reviewer。
7. **证据全局，方向局部**；分支失败不删除全局 evidence。
8. **回退不删除**：statepoint 指针移动；子分支 artifacts/费用/unknown 保留。
9. **预算花费不可退**；未花分配可回收；unknown hold 不因 prune 释放。
10. **unknown 不盲重发**；not_sent 有界重试；代码异常暂停。
11. **Review 独立**：Reviewer 不看作者对话/摘要，只看 artifact + source + frame。
12. **每 claim 最多 1 次修订 + 1 次复审**；`insufficient` 不能当 accepted。
13. **旧 run 只读**；不迁移旧 DB、不改写旧响应/费用/失败。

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
| ADR-034 | 旧 ScienceRepository 测试保留为历史债，不静默删除/跳过，也不纳入当前 gate | 先决定 archive-vs-repair | accepted |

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

## 11. 维护规则

- 每阶段开始/结束更新本文件"当前状态"。
- 新决策追加 ADR；不删除旧 ADR，状态可标 superseded。
- 关键文件变化同步"关键文件"表。
- 不把运行流水写进本文件；流水进 handoff/manifest。
- 历史文档只追加索引，不改写；用户文件不动。
