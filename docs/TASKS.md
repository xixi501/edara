# E-DARA 任务清单

> 维护规则：每完成一项改为 `[x]`，并在"证据"列写 commit、文件、run 目录或命令；未验收的阶段不得勾选阶段 gate。
> 当前阶段：**P4b 3-topic 完成（2 positive / 1 inconclusive）；row-6215 完整真实流程完成（accepted_with_limits）；人工盲评 deferred；P4c/P5 未启动**。详细路线见 [plan](plan.md)，上下文/决策见 [CONTEXT](CONTEXT.md)。

## P0：文档对账与基线冻结

- [x] P0-01 只读核对当前 run 的 decisions/science/reviews/proposal/reads/operations/费用
  - 证据：`4ee7e52b...`：8 decisions、0 science、0 review、1 problem_anchor、1,304 reads、284 model ops、202 summary ops、3,555,788 spent、477,771 held
- [x] P0-02 记录 branch/HEAD/工作树/用户修改
  - 证据：branch `codex/framework-migration`；HEAD `460d4cd475fd00c89081cdd110f1b236ec55261d`；仅 `docs/GROUP-MEETING-2026-10-19.md` 用户修改
- [x] P0-03 归档当前 run，确认不再 resume/开维护包
  - 证据：本文件/`docs/handoffs/phase0.md`；运行目录未写入
- [x] P0-04 重写 `docs/plan.md`
  - 证据：本 commit；三份主文档链接有效
- [x] P0-05 新建 `docs/CONTEXT.md`
  - 证据：本文件同 commit；含 ADR-001..015
- [x] P0-06 新建 `docs/TASKS.md`
  - 证据：本文件
- [x] P0-07 重写 `docs/ARCHITECTURE.md` 为当前/目标架构
- [x] P0-08 重写 `docs/OPERATIONS.md` 为 P0/P1 操作与安全边界
- [x] P0-09 重写 `README.md` 当前状态/能力/限制
- [x] P0-10 更新 `evaluation/README.md` 证据分层/历史状态
- [x] P0-11 标历史 `docs/HANDOFF-2026-10-20.md`、test-catalog、feature-registry
- [x] P0-12 新建 `docs/history/README.md` 历史索引
- [x] P0-13 新建 `evaluation/manifests/p0-baseline-20261020.json`
- [x] P0-14 更新 `docs/docset.json` 文档职责
- [x] P0-15 检查文档链接/JSON 合法性
- [x] P0-16 写 `docs/handoffs/phase0.md`
  - 证据：`docs/handoffs/phase0.md`
- [x] P0-17 本地提交 P0 文档改动（不 push/merge）
  - 证据：`ddac4f7`（docs: establish phase 0 plan, context, and tasks）

**P0 gate**：P0-04..P0-17 全部完成，用户以“继续”授权进入 P1a（2026-10-20）。

## P1a：单篇 Evidence Map（≤$0.4）

- [x] P1a-01 建立薄 runner：jobs/lease/幂等提交
  - 证据：`src/edara/framework/p1a/runner.py`；jobs input_sha/attempt；reconcile
- [x] P1a-02 建立最小 `research.db` schema
  - 证据：`src/edara/framework/p1a/db.py`；10 表 + migration
- [x] P1a-03 Scout：本地 ingest/解析/PaperOutline（外部检索 P1b）
  - 证据：`src/edara/framework/p1a/ingest.py`；Docling markdown + argument-spine selection
- [x] P1a-04 Atomizer：按 section 提取 atom/statement + exact quote
  - 证据：`src/edara/framework/p1a/agents.py`；exact/unique quote gate
- [x] P1a-05 Linker：supports/contradicts/bounds/extends 边
  - 证据：`src/edara/framework/p1a/agents.py`；endpoint 校验
- [x] P1a-06 Evidence Card + claim 硬 Gate/覆盖软 Gate
  - 证据：`rule-source-fidelity/v1`；accepted_with_limits + coverage_gap
- [x] P1a-07 partial admission（有效对象先入库）
  - 证据：`tests/framework/test_p1a_slice.py::test_evidence_map_partial_admission_and_quote_gate`
- [x] P1a-08 关闭 summary/memory；按 section/chunk 读
  - 证据：P1a 无 summary/memory 表/调用；按 section 读
- [x] P1a-09 删除 sync 栈及 4 个测试
  - 证据：`runtime/graph.py`、`policy.py`、`workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个测试已删除
- [x] P1a-10 单篇 fake golden slice
  - 证据：`tests/framework/test_p1a_slice.py` 9 项 + `test_p1a_live_ledger.py` 3 项；LERF PDF fake run `runtime-data/p1a-slice-20261020-v7`（6 admitted/1 relation/7 reviews/$0）
- [x] P1a-11 单篇真实 run（≤$0.4）
  - 证据：`runtime-data/p1a-live-20261020-03`；3 atom + 2 statement / 4 relation / 9 reviews；4 calls all received，attempt=1；cost 7,217 微美元 ≤400,000；无 unknown/not_sent
- [x] P1a-12 `docs/handoffs/phase1a.md`
  - 证据：`docs/handoffs/phase1a.md`；记录 fake 通过、live 阻塞、P1a gate 未通过

**P1a gate**：2–3 atom、3–5 edge、1 份 Evidence Map、1 次 Review；≤$0.4；0 外部维护；0 有效对象丢失；0 summary；崩溃/重启幂等。**工程 gate 已达到并验收（带限制；用户 ok，2026-10-20）**：live 03 为 3 atom / 4 edge / 9 reviews / 7,217 微美元；Review 是机械 source-fidelity gate；崩溃/重启是单测 reconcile，不是真实 kill 注入。

## P1b：Decision Brief + 两个 idea 分支（≤$0.6）

- [x] P1b-01 GapFinder：gap motifs
  - 证据：`p1b/agents.py`；live 2 gaps（measurement_gap、transfer_gap）
- [x] P1b-02 NearestWork：每个 gap/idea 的最近邻检索
  - 证据：arXiv Atom 检索；10 条 work：6 条 gap 级 + 4 条 idea 级（继承 gap 检索）
- [x] P1b-03 Ideator：2 个 idea 分支 + operator/prediction/falsifier
  - 证据：2 branches：measurement / combine
- [x] P1b-04 Critic：独立评审 idea/edge
  - 证据：GLM-5.3-flash 2 条 idea + 4 条 edge reviews；scores 绑定 target hash
- [x] P1b-05 Branch/Statepoint/Budget：spawn/compare/promote/prune
  - 证据：2 branches，每支 300,000 微美元 budget；1 compare、1 promote、1 prune 保留；statepoints before_promote/promoted；现有 live 的 spent 追踪为 0，全局 8,162 为权威
- [x] P1b-06 Decision Brief 装配
  - 证据：`decision_brief.md`/`.json`；最新 brief `brief-d96bf9615802139618288987`
- [x] P1b-07 分支失败/剪枝保留证据/费用
  - 证据：pruned branch 保留；失败 critic 格式调用 512 微美元保留；unknown/not_sent=0
- [x] P1b-08 单篇 fake/真实 run（P1 合计 ≤$1）
  - 证据：P1a 7,217 + P1b 8,162 = 15,379 微美元；live 9 calls，1 次格式失败后显式重跑
- [x] P1b-09 `docs/handoffs/phase1b.md`
  - 证据：`docs/handoffs/phase1b.md`；记录 live、限制和 P2 入口

**P1b gate**：1–2 gap、2 idea、1 NearestWork 表、1 compare、1 promote、1 prune、1 份 Decision Brief；≤$0.6；0 有效对象丢失；0 summary。**工程 gate 达到（带限制，待用户验收）**：2 gaps / 2 ideas / 10 works / 4 edge reviews / 1 compare / 1 promote / 1 prune 保留 / 1 最新 brief / 8,162 微美元；第二个 gap 未生成分支；idea work 继承 gap 检索；NearestWork 未语义审核；Critic 非同行评审。

## P2：多篇证据图 + 方向树 + Method/Plan（≤$5）

- [x] P2-01 3–5 篇检索/解析/证据图
  - 证据：5 篇本地 PDF / 27 admitted evidence
- [x] P2-02 canonical mechanism + Condition 对齐
  - 证据：8 mechanisms / 8 conditions
- [x] P2-03 2–3 gap、2–3 idea、method 分支
  - 证据：3 gaps / 3 ideas / 1 method
- [x] P2-04 best-first；promote/prune/merge/stale/rollback
  - 证据：1 promote / 1 merge / 1 prune；受控 stale+rollback drill
- [x] P2-05 完整 subagents；Critic 独立模型家族/context
  - 证据：DeepSeek 生成 + GLM Critic
- [x] P2-06 Review 4–8 条/批；partial admission
  - 证据：3 idea + 1 method = 4 条 review，batch `batch-c655f675b034cc0db46c`
- [x] P2-07 一张 recovery 表；删除 lane/guard/attempt/continuation
  - 证据：`p2_recovery` 4 行；`jobs.phase=p2` + reconcile
- [x] P2-08 CLI 9 命令；冻结 study/report/experiment
  - 证据：10 命令（run/status/export/rollback/stale/papers/graph/gaps/ideas/methods）
- [x] P2-09 测试 100–150；真实多篇 run（≤$5）
  - 证据：P2 collected tests 102；真实 run 78,491 微美元
- [x] P2-10 `docs/handoffs/phase2.md`
  - 证据：`docs/handoffs/phase2.md`

**P2 gate**：3–5 篇、2–3 gap、2–3 idea、1–2 method、1 promote/merge、1 prune、1 stale/rollback；0 unknown 重发；0 未入账；0 外部维护。**本地五篇 gate 达到（带限制）**：102 P2 collected tests / 10 CLI / review batch 4 / recovery 4 行 / 78,491 微美元；stale 为受控演练，无实验。

## P3：Proposal + UX

- [x] P3-01 选中/merge 分支 → Designer Method/Plan
  - 证据：P2 promoted branch + method
- [x] P3-02 Editor 装配 Proposal
  - 证据：中文 `proposal.md` / `proposal.json`
- [x] P3-03 Final Reviewer 终审
  - 证据：accepted_with_limits；incomplete 不得 accepted；14 项 Rubric 全部评分；16 P3 tests
- [x] P3-04 CLI 11 命令 + `tree` + export
  - 证据：run/status/export/show/review/tree/ledger/claims/sources
- [x] P3-05 可读性/可追溯性验收（不宣称科学有效性）
  - 证据：12 claims 全部带 evidence ID；Final Review readability 5/traceability 5
- [x] P3-06 `docs/handoffs/phase3.md`
  - 证据：`docs/handoffs/phase3.md`

**P3 gate**：一份可读 Proposal 或明确 incomplete；人能回答缺口/依据/验证/反证；无 fake acceptance。**P3 最小可用版达到（带限制）**：accepted_with_limits / 12 claims / 11 CLI / 14 tests / 14 Rubrics 全部评分 / 14,144 微美元；动态 rubric 未自动激活。

## P4：可选能力（单独授权）

- [ ] P4-01 人工盲评/baseline
- [ ] P4-02 JEV 选段
- [ ] P4-03 memory
- [ ] P4-04 外部评委
- [ ] P4-05 真实实验/报告/Study

## 文档维护

- [ ] 每阶段开始：更新 plan 当前阶段、CONTEXT 当前状态、TASKS gate
- [ ] 每阶段结束：写 `docs/handoffs/phaseN.md`；更新三份主文档
- [ ] 每个 ADR：追加到 CONTEXT，不删除旧 ADR
- [ ] 历史文档/manifest：只追加索引，不改写
- [ ] 用户文件 `docs/GROUP-MEETING-2026-10-19.md`：不覆盖、不提交


## P4b：Baseline + multi-topic

- [x] P4b-01 B1 一次性强模型 baseline
- [x] P4b-02 B2 P2 Brief-only
- [x] P4b-03 B3 无 evidence baseline
- [x] P4b-04 结构指标与随机顺序盲评
- [x] P4b-05 report/manifest
- [x] P4b-06 multi-topic harness（manifest + 聚合）
- [x] P4b-07 AI Idea Bench row adapter（public-only；3–5 refs；private answer 拒绝）
- [x] P4b-08 真实 3 topic（row-13/560/3067）
- [x] P4b-09 一键 `run-row`（row → P2 → P3 → P4b）
- [x] P4b-10 row-6215（code）P2/P3 + P4b（6-paper 含 Scout JaCoText）
- [ ] P4b-11 第 4–5 个 topic
- [ ] P4b-12 人工盲评（deferred）


## UI-1：只读流程台

- [x] UI-1-01 FastAPI 只读 API（runs/pipeline/evidence/proposal/ledger/baseline）
- [x] UI-1-02 静态 6 页面 + 运行切换
- [x] UI-1-03 SQLite `mode=ro`，无写 API
- [x] UI-1-04 3 个真实 workspace smoke + 2 UI tests
- [x] UI-2-01 Proposal HITL approve/reject/request_revision/annotate + append-only audit
- [x] UI-2-02 Rubric candidate 审批（approve sandbox/reject/request validation）
- [x] UI-3 多 run/topic Comparison 页
- [x] S-01 Scout v1：topic 检索→reference，0 evidence
- [x] S-02 选中 reference 的 PDF→P1a evidence admission（live 4 admitted）
- [x] FF-01 row-6215 完整真实流程（6 papers→Proposal→P4b）
- [x] FF-02 P2 受控增量：archive + rebuild（live 7-paper 验证）
- [x] FF-03 P2 targeted retarget：impact + 重评 affected ideas + 新 method/brief（live）
- [x] FF-07 P3 v3：retarget 后版本化重跑（v3 11 claims；v1/v2 保留）
- [x] PS-01 Policy auto-supplement：一次请求→一次 admission→retarget（fake）
- [x] PS-02 live auto-supplement 成功（OpenAlex，8 papers，3 affected ideas）
- [x] PS-03 live auto 后 P3 v4 / P4b v4（v4 9 claims）
- [x] REL-01 冻结 v4 为当前正式版本
- [x] REL-01b `--allow-new-version` 版本锁
- [x] REL-01c 误入论文 `quarantine` 审计隔离
- [x] POLICY-01 mission state inspector + UI
- [x] POLICY-02 DeepSeek PolicyLoop + GLM 高风险审计
- [x] POLICY-03 v4 stop live + shadow p3/p4b live
- [x] POLICY-04 p2/supplement dispatcher + fake tests
- [x] POLICY-05 pause/resume/cancel + UI controls
- [x] POLICY-06 run lease, idempotency, action budget validation
- [x] POLICY-07 in-process UI worker; no per-resume subprocess
- [x] TOPIC-01 topic intake + optional PDF upload
- [x] SCOUT-01 reference-only scout + single-paper admit
- [x] TOPIC-02 DeepSeek topic brief + GLM coverage judge
- [x] REFACTOR-01 remove duplicate Scout query planner
- [x] BUDGET-01 run hard cap + stage soft target
- [x] BUDGET-02 paused_budget + explicit budget grants + UI recovery
- [x] BUDGET-03 skip optional / switch profile / rollback decisions
- [x] UI-04 Versions 页与 Policy next action
- [x] QUERY-01 query planner 离线测试
- [x] REL-02 一条命令恢复 P2→P3/P4b（fake；P2 已存在）
- [x] REL-03a raw row→P2→P3→P4b 一条命令（fake）
- [x] REL-03b auto-supplement 路径端到端跑通（full-row-6215-rel03b；P4b provisional_negative；需显式 query）
- [ ] REL-03c 无显式 query 的稳定 auto 触发
- [x] FF-04 live P2 supplement（7 papers，旧 Proposal 保留）
- [x] FF-05 P3 版本化重跑（v2 创建，v1 归档保留）
- [x] FF-06 新旧 Proposal + P4b 对比
- [ ] UI-2-03 pause/resume（需要 runner 控制面）


## 系统收口

- [x] SC-01 计划对账（原始 vs 实际、extensions、停止条件）
- [x] SC-02 P3 命令面正式调整并写入 plan
- [x] SC-03 provider 兼容层集中化 + 回归测试
- [x] SC-04 legacy test debt bounded audit（5 failed/1 passed，旧 ScienceRepository）
- [x] SC-05 旧 ScienceRepository hard retired（tag `archive/pre-legacy-retirement-20261020`）
- [x] SC-06 旧代码/测试删除，`edara-framework` 入口移除；tag 保留快照
