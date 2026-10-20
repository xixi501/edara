# Phase 2 交接：本地五篇论文的跨论文证据图与 Method/Plan

> 状态：**P2 本地五篇切片完成；P2 全量 gate 未全部满足；P3 未启动。**
> 日期：2026-10-20
> 工作区：`runtime-data/p2-local-20261020-01`
> P2 花费：**77,382 微美元**（≤ $5）
> 代码提交：`659f089`（feat(p2): add local five-paper evidence graph and method slice）

## 1. 身份与边界

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| 语料 | phase4 的 5 篇本地 PDF：3DGS、LERF、SAM、Weakly Supervised 3D Open-vocab Seg、Contrastive Lift |
| 解析 | Docling，复用 phase4 的 parser cache；每篇选 3 个 section |
| 模型 | DeepSeek `deepseek-flash`（atomize/canonical/cross/gap/idea/method）；GLM `GLM-5.3-flash`（P2 Critic） |
| 旧 run | `4ee7e52b…` 只读；未写旧 DB |
| 用户文件 | `docs/GROUP-MEETING-2026-10-19.md` 未触碰 |
| P2 code commit | `659f089` |
| 预算 | P2 5,000,000 微美元 cap；实际 77,382 |

## 2. 本阶段做了什么

- 新建 `src/edara/framework/p2/`：五篇本地语料 ingest、跨论文 canonical mechanism/condition、跨论文边、3 个 gaps、3 个 ideas、独立 Critic、merge/promote/prune、statepoint/rollback、Method/Plan、P2 Decision Brief。
- 复用 P1a 的 Atomizer/Linker/RuleReviewer 逐篇抽取与来源保真；P2 只追加跨论文结构，不复制或改写 P1 evidence。
- 新增 `edara-p2 run/status/export/rollback/stale` CLI。
- 处理了 4 类真实运行问题并保留费用：
  1. 模型把 JSON 放在 `reasoning_content`，content 为空；
  2. canonicalize 4096 token 输出被截断；
  3. GapFinder 返回自由文本 motif，规范化为允许词表；
  4. Method validation 返回对象而非字符串，规范化为文本。
- 执行了受控 stale/rollback drill：把 method branch 标 stale，再按 `before_stale` statepoint 恢复 promoted；branch 未删除。

## 3. 实际 live 结果

| 项 | 值 |
|---|---|
| papers | 5 |
| admitted evidence | 27 |
| canonical mechanisms | 8 |
| conditions | 8 |
| cross-paper edges | 6 |
| gaps | 3 |
| ideas | 3 |
| idea Critic reviews | 3（accepted / accepted_with_limits） |
| branches | 3 idea + 1 method |
| promote / merge / prune | 1 / 1 / 1（pruned 保留） |
| methods | 1 |
| Decision Brief | 1 个最新版本（2 个版本保留） |
| calls | 32 |
| unknown / not_sent | 0 / 0 |
| external maintenance | 0 |
| cost | 77,382 微美元 |
| status | `done` |

Promoted idea：`pbr-34ceec507ab8ecad6b0e` — **Factorial ablation separating multi-view CLIP smoothing from patch-level selection in 3D open-vocabulary segmentation**（combine，4.4）

Merged：`pbr-f8fede4a04c32b20590f` — gradient-control boundary assay（3.95）

Pruned：`pbr-6e7fa62b28936b3f1aa4` — shared object-query benchmark（3.7）

Method：`pmethod-63a4bd43a2dbc2e4dc20` / branch `pmbr-924fb96b74bfe4e60c1d`。

## 4. 验证与未满足项

### 4.1 已通过

- 5 篇本地论文、27 条 admitted evidence。
- 8 canonical mechanisms / 8 conditions / 6 cross-paper edges。
- 3 gaps / 3 ideas / 3 Critic reviews。
- 1 promoted / 1 merged / 1 pruned（保留）。
- 1 Method/Plan。
- 受控 stale/rollback drill。
- 0 unknown、0 not_sent、0 外部 maintenance。
- 费用 77,382 微美元 ≤ 5,000,000。
- 定向测试：**60 passed**（P1a/P1b/P2/version/CLI）；P2 测试 12 项。

### 4.2 未满足（P2 全量 gate）

| 项 | 计划 | 实际 |
|---|---|---|
| P2 测试 | 100–150 | **12** |
| P2 CLI | 9 命令 | **5**（run/status/export/rollback/stale） |
| Review batch | 4–8/批 | 3 条 idea review，无批表 |
| Recovery | 一张 recovery 表 | `jobs.phase='p2'` + reconcile |
| Stale | 自然 stale 或 rollback | 受控 stale drill |
| 全量测试 | — | 旧 `science_repository` 测试仍红；未作为 P1/P2 gate |

因此这份交接只声明 **P2 本地五篇切片完成**，不声明 P2 全量 gate 通过。

## 5. P2 文件

- `src/edara/framework/p2/{models,db,agents,policy,runner,cli,fake}.py`
- `tests/framework/test_p2_slice.py`（12 项）
- `evaluation/manifests/p2-local-five-paper-20261020.json`
- 运行产物：`runtime-data/p2-local-20261020-01/p2_decision_brief.md`

## 6. 回滚

- 代码回滚：`git revert <P2 commits>`；历史保留。
- 数据回滚：`edara-p2 rollback --workspace <workspace> --statepoint <id>`；merged/pruned branch、失败调用、费用都保留。
- 旧 run、旧响应、旧费用、P1 evidence 不改写。

## 7. 下一入口

- 用户先判断：接受当前 P2 切片，先补 P2 全量 gate（测试/CLI/recovery/review batch），还是暂停。
- **P3 不启动**，直到 P2 的验收边界明确。
- 全量旧测试债与 P2 分开处理，不混入 P2 费用/验收。
