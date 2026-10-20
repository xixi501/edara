# Phase 1b 交接：Decision Brief + 两个 idea 分支

> 状态：**P1b 工程 gate 达到（带限制，待用户验收）；P2 未启动。**
> 日期：2026-10-20
> 代码提交：`ae7627f`、`a107b7f`、`a8069cf`（feat/fix P1b）
> 上一阶段：P1a `e087ac7` / 交接 `0923373`

## 1. 身份与边界

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| P1b code commits | `ae7627f`（主体）、`a107b7f`（idea work/edge critic/budget/reconcile）、`a8069cf`（brief upsert） |
| P1a code commits | `b83d03c`、`599d234`、`e087ac7` |
| P1b workspace | `runtime-data/p1a-live-20261020-03`（在 P1a live workspace 上追加 P1b 表） |
| 旧 run | `4ee7e52b4ead42db8059459cb82c0a3c` 只读；未写旧 DB |
| 用户修改 | `docs/GROUP-MEETING-2026-10-19.md` 未触碰、未提交 |
| 模型 | Gap/Idea：DeepSeek `deepseek-flash`；Critic：GLM `GLM-5.3-flash` |
| 预算 | P1a 7,217 + P1b 8,162 = **15,379 微美元**（≤ $1） |

## 2. 本阶段做了什么

- 新建 `src/edara/framework/p1b/`：
  - `GapFinder`：从 admitted evidence/relations 提出 1–2 个 grounded gap，必须引用真实 evidence ID；motif 限定。
  - `NearestWork`：每个 gap 用 arXiv Atom API 检索最多 3 条，显式记录 query/source/url/abstract；无结果失败，不静默编造。
  - `Ideator`：为第一个 grounded gap 生成 2 个 idea/分支；operator 限定；prediction/falsifier 必填。
  - `Critic`：跨模型 GLM 独立评审，scores/verdict/findings 写入 `reviews`，绑定 idea target hash。
  - `Comparator`：加权 Critic 分数 + testability/novelty tie-break；只从 accepted/accepted_with_limits 中选 winner；两者都 rejected/insufficient 则失败。
  - `promote/prune`：winner promoted，loser pruned 但保留；statepoints before/after；不删除 branch/idea/费用。
  - `Decision Brief`：Evidence、Gaps、NearestWork、2 branches、Critic、compare、promote/prune、limitations。
  - `rollback`：按 statepoint 恢复 branch/idea 状态，不删除 artifacts。
- P1b 使用同一 `research.db`，通过 `jobs.phase='p1b'` 与 P1a 预算隔离；P1a evidence 只读，不复制第二份权威。
- 修复 live 中的两个真实问题：
  - arXiv 精确 phrase 检索对模型长 query 返回 0；改为 salient terms OR + source-title exclusion + broader fallback，并显式失败。
  - GLM Critic 返回 Markdown JSON fence；ledger 保留原始响应，客户端做**一次有界格式解析**，不伪造字段。
- 第一次 P1b live 的 2,496 µ$ gap 调用、第一次 critic 512 µ$ 格式失败都保留在 `calls`，没有删除或改写。

## 3. 实际 live 证据

workspace 同上。

| 项 | 值 |
|---|---|
| gaps | 2（measurement_gap、transfer_gap） |
| nearest work | 10 条（6 条 gap 级 + 4 条 idea 级，idea 级继承 gap 检索） |
| ideas / branches | 2 / 2（measurement、combine） |
| Critic reviews | 2 条 idea + 4 条 edge，均 accepted_with_limits |
| compare | 1 |
| promote / prune | 1 / 1（pruned branch 保留） |
| Decision Brief | 1 个最新版本（`brief-d96bf9615802139618288987`）；3 个历史版本保留 |
| calls | 9 个 received；1 次 format failure 后显式重跑 |
| unknown / not_sent | 0 / 0 |
| P1b cost | 8,162 微美元 |
| P1 total | 15,379 微美元 |
| 状态 | `done` |

Promoted：

- `br-d086f3503ed30c4d83d9` — **Prompt- and Scale-Conditioned Relevancy Calibration**（measurement，4.25）

Pruned but preserved：

- `br-f4d78e0458879b0d32b2` — **Dual-Path Agreement Replaces Point Threshold for Existence**（combine，3.95）

## 4. 验证

```text
python tools/test_runner.py run -- \
  tests/framework/test_p1a_slice.py tests/framework/test_p1a_live_ledger.py \
  tests/framework/test_p1b_slice.py tests/framework/test_p1b_search.py \
  tests/framework/test_version.py tests/framework/test_cli.py -q
48 passed in 13.46s
```

P1b 测试 15 项：gap grounding/invalid ID、arXiv parser/fake search、branch spawn、independent critic、compare/promote/prune preservation、statepoint rollback、Decision Brief、CLI fake/status/export。

**未验证**：

- 全量 pytest（只跑定向 40 项）。
- 真实进程 kill 注入；P1b runner 有 stale job/call reconcile 单测，不是实际崩溃演练。
- NearestWork 的语义相关性；它是 query-based arXiv 表，不是人工/模型语义最近邻。
- 第二个 gap 的 idea 分支：保留了 gap 和 nearest work，但 P1b 只给第一个 gap 生成 2 个分支。
- P1b Critic 是跨模型/独立 prompt，不是同行评审。
- 每支 branch 记录 300,000 微美元 budget，但实际硬约束是 P1b 全局 600,000；现有 live 的 per-branch spent 未回填，全局 8,162 为权威。
- 无实验；所有 prediction 都是 prospective。
- Feature Registry 未新增 P1b 条目：现有 registry 168 features 本身大量路径失效、标记历史；P1b 用 `evaluation/manifests/p1b-decision-brief-20261020.json` 记录，registry 重建在 P2 处理。

## 5. Gate 对照

| 条件 | 状态 | 说明 |
|---|---|---|
| 1–2 gap | 通过 | 2 |
| 2 idea | 通过 | 2 个不同 operator |
| 1 NearestWork 表 | 通过 | 10 行（6 gap + 4 idea） |
| 1 compare | 通过 | 1 |
| 1 promote | 通过 | 1 |
| 1 prune（保留） | 通过 | 1，branch 行仍在 |
| 1 Decision Brief | 通过 | 最新版本 |
| ≤$0.6 | 通过 | 8,162 微美元 |
| 0 有效对象丢失 | 通过 | 失败/剪枝/旧分支保留 |
| 0 summary | 通过 | 无 summary 调用 |

**结论：P1b 工程 gate 达到，带上述限制；等待用户验收，P2 不启动。**

## 6. 重跑/操作

```powershell
$env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY','User')
$env:AUTODL_API_KEY = [Environment]::GetEnvironmentVariable('AUTODL_API_KEY','User')

.venv/Scripts/python.exe -B -m edara.framework.p1b run `
  --workspace <p1a-workspace> `
  --mode live --search arxiv `
  --gap-model-config <fixed-deepseek-profile.json> `
  --idea-model-config <fixed-deepseek-profile.json> `
  --critic-model-config <fixed-glm-profile.json> `
  --budget-microusd 600000
```

- P1b 只能跑在已有 P1a map 的 workspace 上。
- 固定 profile 必须去掉 `capacity_policy`，并把 `parameters.max_tokens` 设为 4096。
- 不要把 API key 写入仓库/文档/命令历史。
- `edara-p1b export` 只重写 brief，不发起模型调用；`edara-p1b rollback --statepoint <id>` 只改状态，不删 artifacts。

## 7. 回滚

- 代码回滚：`git revert ae7627f`；历史保留。
- 数据回滚：`edara-p1b rollback --workspace <workspace> --statepoint <id>`；`p1b_comparisons`、pruned branch、calls 都保留。
- 不回滚/不删除 P1a evidence、旧 run、旧响应、旧费用。

## 8. 下一入口

- 用户验收 P1b 后，才进入 P2：3–5 篇、跨论文证据图、2–3 gap/idea、Method/Plan、merge/stale/rollback、≤$5。
- P2 不得复用 P1b 的 600,000 微美元 cap；另设预算。
- P1b 的第二个 gap（transfer_gap）作为 P2 的输入候选，不删除。
