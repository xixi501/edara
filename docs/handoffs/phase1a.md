# Phase 1a 交接：单篇 Evidence Map

> 状态：**实现完成，fake/PDF 流水线通过；live 单篇未执行；P1a gate 未通过，不进入 P1b。**
> 日期：2026-10-20
> 代码提交：`b83d03c`（feat(p1a): add single-paper evidence map slice）
> 上一稳定点：`cbb3c22`（P0 文档完成）

## 1. 身份与边界

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| P1a code commits | `b83d03c`（切片）、`599d234`（live profile readiness guard） |
| P1a handoff commit | `8170ee8`（本文件） |
| P0 起始 HEAD | `460d4cd475fd00c89081cdd110f1b236ec55261d` |
| 用户修改 | `docs/GROUP-MEETING-2026-10-19.md` 未触碰、未提交 |
| 旧 run | `4ee7e52b4ead42db8059459cb82c0a3c` 只读；未 resume、未写旧 DB |
| 付费调用 | 0；当前会话无 `DEEPSEEK_API_KEY` |

## 2. 本阶段做了什么

- 新建 `src/edara/framework/p1a/` 薄切片：10 张表的 `research.db`、job runner、RulePolicy、Atomizer、Linker、`rule-source-fidelity/v1` Reviewer、Evidence Map、CLI。
- ingest 支持本地 Markdown/text/JSON/PDF；PDF 走 Docling 子进程并优先使用 `structure.markdown` 分节；选择 Abstract + 一个 method 节 + 一个 experiment 节。
- quote 必须 exact 且唯一；找不到/重复的 quote 进 rejected 并记录 `quote_missing`；有效对象先入库，实现 partial admission。
- Reviewer 只做来源保真/端点/覆盖检查，admitted 统一记 `accepted_with_limits`，finding 明确 `semantic_support_not_reviewed`；不冒充独立科学 Review。
- live ledger：`prepared → dispatching → received_raw → received`；quote 在 HTTP 前原子 reservation；unknown 保留 held；not_sent 有界重试；启动时把 stale `running`/`dispatching` 保守关成 blocked/unknown。
- fake/live 用 `run_mode` 隔离；paper id 带 mode；`run_budget_microusd` 冻结在 meta。
- 删除 test-only sync 栈：`runtime/graph.py`、`runtime/policy.py`、`runtime/workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个 sync 测试。
- 更新 `docs/plan.md`、`CONTEXT.md`、`TASKS.md`、`phase0.md`、`evaluation/README.md`，新增 `evaluation/manifests/p1a-slice-20261020.json`。

## 3. 验证

### 3.1 测试

```text
python tools/test_runner.py run -- tests/framework/test_p1a_slice.py tests/framework/test_p1a_live_ledger.py tests/framework/test_version.py tests/framework/test_cli.py -q
30 passed in 11.73s
```

覆盖：golden slice、partial admission、quote 缺失/歧义、coverage soft gate、unknown stop、budget stop、mode mismatch、empty→incomplete、live reservation/held、missing credential fail-closed、CLI fake。

### 3.2 LERF PDF fake run

- workspace label：`runtime-data/p1a-slice-20261020-v7`
- mode：`fake`；provider：fixture；cost：0 微美元；budget：400,000 微美元
- paper：LERF: Language Embedded Radiance Fields；raw sha256 `3c018686…`
- sections：20；selected：3（Abstract、3. Language Embedded Radiance Fields、4. Experiments）
- evidence：6（6 admitted、0 rejected）；relations：1；reviews：7
- 结果：`done`

**这是 fake/heuristic 运行，不是科学结果。** 它证明 PDF 分节、source gate、partial admission、map 写出和 CLI 路径；不证明 claim 的科学正确性。

### 3.3 未验证

- live 单篇（P1a-11）：**阻塞**，当前会话没有 `DEEPSEEK_API_KEY`；没有发起付费调用。
- 崩溃注入/进程 kill 的真实恢复：只有代码级 reconcile 与 ledger 测试，没有真实 kill 测试。
- 全量 pytest：只跑定向 30 项；删除 sync 栈后未跑完整套件。
- 近邻检索/1–2 近邻：P1a 明确不做（ADR-016），P1b 起要求。
- Feature Registry 未新增 P1a 条目：现有 registry 168 features 本身大量路径失效、标记历史；P1a 用 manifest 记录，registry 重建在 P2 处理。

## 4. P1a 验收对照

| 条件 | 状态 | 说明 |
|---|---|---|
| 1 篇论文 | 通过（fake） | LERF PDF；本地 ingest |
| 2–3 atom、3–5 edge | 未按科学意义通过 | fake 有 6 evidence/1 relation；关系数量不足 3 |
| 1 份 Evidence Map | 通过（fake） | `evidence_map.md` + `.json` |
| 1 次 Review | 机械 Review 通过 | 不是独立科学 Review |
| ≤$0.4 | 通过（0 花费） | 但未测 live 成本 |
| 0 外部维护 | 通过 | 无 maintenance/guard 调用 |
| 0 有效对象丢失 | 测试覆盖 partial | 无真实 kill 注入 |
| 0 summary | 通过 | 无 summary 表/调用 |
| 崩溃/重启幂等 | 代码/单测覆盖 | 未做真实 kill |
| not_sent 有界 / unknown 保留 | 代码/ledger 测试 | 未真实触发 |
| **live 单篇** | **未通过** | 缺凭证；P1a gate 不成立 |

## 5. live 单篇入口（用户设置凭证后）

1. 在会话环境设置 `DEEPSEEK_API_KEY`（不要写入仓库/文档）。
2. 准备一个固定容量 profile：从现有 live config 的 `models.evidence` 复制，删除 `capacity_policy`，保留 `credential_env`、`pricing`、`context_window`、`max_output_tokens`；放到仓库外临时路径。
3. 运行：

```text
python -m edara.framework.p1a run \
  --workspace <new-runtime-workspace> \
  --paper <LERF.pdf> \
  --title "LERF: Language Embedded Radiance Fields" \
  --mode live \
  --model-config <fixed-profile.json> \
  --parser-config <parser.json> \
  --parser-workspace <existing-parser-cache-workspace> \
  --max-sections 3 \
  --budget-microusd 400000
```

4. 验收：真实 cost ≤400,000 微美元；至少 2 个 admitted atom、3 条 relation；unknown 不得被当成功；map 写明 reviewer 边界；不得写旧 run。
5. 若 live 输出不足 3 条 relation，先修 linker/证据覆盖，不要用 fake 结果补。

## 6. 回滚

- 代码回滚：`git revert b83d03c`（保留历史，不 force）。
- 若只回滚删除的 sync 栈：从 `cbb3c22` 恢复 6 个源文件与 4 个测试；但不要恢复为默认可执行路径。
- 旧 run/旧响应/旧费用/旧 Review 不改写；P1a workspace 可保留为证据，不删除。

## 7. 下一入口

- **不进入 P1b**，直到 live 单篇通过并写 P1a gate 记录。
- 用户设置凭证后可继续 P1a-11；否则 P1a 保持“实现完成、live 阻塞”。
- P1b 的第一件事是 GapFinder/NearestWork/2 idea branches；不要在 P1a 里预埋分支树。
