# Phase 1a 交接：单篇 Evidence Map

> 状态：**P1a 工程 gate 达到并已验收（带限制）；live 单篇已跑通；后续 P1b 已启动。**
> 验收：用户 2026-10-20 回复“ok”；本文件保留 P1a 结束时快照。
> 日期：2026-10-20
> 代码提交：`b83d03c`（切片）、`599d234`（live readiness guard）；本阶段后续提交记录在文末。
> 上一稳定点：`cbb3c22`（P0 文档完成）

## 1. 身份与边界

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| P1a 代码 | `b83d03c`、`599d234`、`e087ac7`（capped extraction/quote gate + live gate） |
| P0 起始 HEAD | `460d4cd475fd00c89081cdd110f1b236ec55261d` |
| 用户修改 | `docs/GROUP-MEETING-2026-10-19.md` 未触碰、未提交 |
| 旧 run | `4ee7e52b4ead42db8059459cb82c0a3c` 只读；未 resume、未写旧 DB |
| live 凭证 | 用户 Windows User 环境已有 `DEEPSEEK_API_KEY`；本会话通过同一命令临时加载，未打印/未入库 |

## 2. 本阶段做了什么

- 新建 `src/edara/framework/p1a/` 薄切片：10 张表的 `research.db`、job runner、RulePolicy、Atomizer、Linker、`rule-source-fidelity/v1` Reviewer、Evidence Map、CLI。
- ingest 支持本地 Markdown/text/JSON/PDF；PDF 走 Docling 子进程并优先使用 `structure.markdown` 分节；选择 Abstract + 一个 method 节 + 一个 experiment 子节（优先 localization/existence/ablation/qualitative）。
- **P1a 上限**：每 section 最多 1 atom + 1 statement；每 paper 最多 5 条 relation；避免一次抽取膨胀。
- quote 必须 exact 且唯一；缺失/重复的 quote 进 rejected 并记录 `quote_missing`；表格行/图表 caption/数字碎片进 rejected 并记录 `quote_not_support`；有效对象先入库，实现 partial admission。
- Reviewer 只做来源保真/端点/覆盖检查，admitted 统一记 `accepted_with_limits`，finding 明确 `semantic_support_not_reviewed`；不冒充独立科学 Review。
- live ledger：`prepared → dispatching → received_raw → received`；quote 在 HTTP 前原子 reservation；unknown 保留 held；not_sent 有界重试；启动时把 stale `running`/`dispatching` 保守关成 blocked/unknown。
- fake/live 用 `run_mode` 隔离；paper id 带 mode；`run_budget_microusd` 冻结在 meta。
- 删除 test-only sync 栈：`runtime/graph.py`、`runtime/policy.py`、`runtime/workers.py`、`domain/kernel.py`、`storage/repository.py`、`storage/calls.py` 及 4 个 sync 测试。
- 更新 `docs/plan.md`、`CONTEXT.md`、`TASKS.md`、`README.md`、`ARCHITECTURE.md`、`OPERATIONS.md`、`evaluation/README.md`，新增 `evaluation/manifests/p1a-slice-20261020.json`。

## 3. 验证

### 3.1 测试

```text
python tools/test_runner.py run -- tests/framework/test_p1a_slice.py tests/framework/test_p1a_live_ledger.py tests/framework/test_version.py tests/framework/test_cli.py -q
32 passed in 11.93s
```

P1a 测试 12 项：golden slice、partial admission、quote 缺失/歧义、表格 quote 拒绝、coverage soft gate、unknown stop、budget stop、mode mismatch、empty→incomplete、live reservation/held、missing credential fail-closed、restart reconcile、CLI fake。

### 3.2 fake run

- workspace：`runtime-data/p1a-slice-20261020-v7`
- mode：`fake`；provider：fixture；cost：0；budget：400,000 微美元
- sections 20 / selected 3；evidence 6 / relations 1 / reviews 7；status `done`
- 用于验证 PDF 分节、source gate、partial admission、map 写出和 CLI；**不是科学结果**。

### 3.3 live run（P1a 验收）

- workspace：`runtime-data/p1a-live-20261020-03`
- model：`deepseek-flash`；credential env：`DEEPSEEK_API_KEY`
- sections 20 / selected 3：Abstract、3. Language Embedded Radiance Fields、4.2. Existence Determination
- **3 atoms + 2 statements = 5 admitted evidence；4 relations；9 reviews**
- 4 calls，全部 `received`，attempt=1；unknown=0；not_sent=0
- **cost 7,217 微美元（$0.007217）≤ 400,000 微美元**
- status `done`；无外部 maintenance；无 summary
- 证据摘要：LERF 将 CLIP embedding 体渲染进 NeRF；存在性判断用 relevancy threshold；实验段有 LSeg 3D 的定性失败/局限陈述。relation 为 3 supports + 1 extends。

### 3.4 未验证

- 真实进程 kill / 崩溃注入：只有 unit-level reconcile 测试，没有真实 kill。
- 全量 pytest：只跑定向 32 项；删除 sync 栈后未跑完整套件。
- 独立科学 Review：P1a 只有 mechanical source-fidelity；P1b 的 Critic 未开始。
- Feature Registry 未新增 P1a 条目：现有 registry 168 features 本身大量路径失效、标记历史；P1a 用 manifest 记录，registry 重建在 P2 处理。

## 4. P1a 验收对照

| 条件 | 状态 | 说明 |
|---|---|---|
| 1 篇论文 | 通过 | LERF PDF；本地 ingest |
| 2–3 atom | 通过 | 3 atoms |
| 3–5 edge | 通过 | 4 relations |
| 1 份 Evidence Map | 通过 | `evidence_map.md` + `.json` |
| 1 次 Review | 通过（带限制） | 9 次 mechanical source-fidelity reviews；不是独立科学 Review |
| ≤$0.4 | 通过 | 7,217 微美元 |
| 0 外部维护 | 通过 | 无 maintenance/guard 调用 |
| 0 有效对象丢失 | 通过（live） | 5/5 admitted；partial admission 有测试 |
| 0 summary | 通过 | 无 summary 表/调用 |
| 崩溃/重启幂等 | 代码/单测覆盖 | 未做真实 kill |
| not_sent 有界 / unknown 保留 | 代码/ledger 测试 | live 未触发；reconcile 测试覆盖 |
| **工程 gate** | **达到（带限制，待用户验收）** | 科学有效性未证；P1b 不做自动晋升 |

## 5. live 重跑方式

用户环境已有 Windows User 级 `DEEPSEEK_API_KEY`。因为 DSH 进程启动早于变量设置，`Process` 环境没有它；在**同一条** pwsh 命令里加载 User 值即可，不要打印变量：

```powershell
$env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY','User')
.venv/Scripts/python.exe -B -m edara.framework.p1a run `
  --workspace <new-runtime-workspace> `
  --paper <LERF.pdf> `
  --title "LERF: Language Embedded Radiance Fields" `
  --mode live `
  --model-config <fixed-profile.json> `
  --parser-config <parser.json> `
  --parser-workspace <existing-parser-cache-workspace> `
  --max-sections 3 `
  --budget-microusd 400000
```

固定 profile：从现有 live config 的 `models.evidence` 复制，删除 `capacity_policy`，保留 `credential_env`、`pricing`、`context_window`、`max_output_tokens`，并把 `parameters.max_tokens` 设为 4096。不要让 `max_available` 进入 P1a。

## 6. 回滚

- 代码回滚：`git revert <P1a commits>`（保留历史，不 force）。
- 若只回滚删除的 sync 栈：从 `cbb3c22` 恢复 6 个源文件与 4 个测试；但不要恢复为默认可执行路径。
- 旧 run/旧响应/旧费用/旧 Review 不改写；P1a workspace 可保留为证据，不删除。

## 7. 下一入口

- **P1b 尚未启动。** P1b 第一件事是 GapFinder + NearestWork，然后 2 个 idea 分支、Critic、compare/promote/prune、Decision Brief；不要在 P1a 里预埋分支树。
- P1a 的 3 atom/4 edge 只是来源保真证据，不是科学接受；P1b 必须用独立 Critic 和覆盖/反例检查。
- 任何 P1b live 支出另设预算，不复用 P1a 的 400,000 微美元 cap。
