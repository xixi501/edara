# Phase 3 交接：可读 Proposal + Final Review

> 状态：**P3 最小可用版完成；可读性/可追溯性 gate 达到（带限制）；P4 未启动。**
> 日期：2026-10-20
> 工作区：`runtime-data/p2-local-20261020-01`（在 P2 数据上追加 P3，不复制/改写 P1/P2）
> P3 花费：**14,144 微美元**（cap 1,000,000）
> P1+P2+P3 合计：**108,014 微美元**
> 代码提交：`35a9ee8`（Proposal）、`961895f`（14 Rubrics/动态 registry）、`6110b54`（revision/hash/learner）

## 1. 身份

| 项 | 值 |
|---|---|
| branch | `codex/framework-migration` |
| P3 code commits | `35a9ee8`、`961895f`、`6110b54` |
| Proposal | `p3prop-1df0d95ad500c6972bb53017` |
| 状态 | `accepted_with_limits` |
| P2 promoted | `pbr-34ceec507ab8ecad6b0e` |
| P2 method | `pmethod-63a4bd43a2dbc2e4dc20` |
| 旧 run | `4ee7e52b…` 只读 |
| 用户文件 | `docs/GROUP-MEETING-2026-10-19.md` 未触碰 |

## 2. 本阶段做了什么

- 新建 `src/edara/framework/p3/`：Editor、Final Reviewer、Proposal writer、CLI。
- 输入只来自 P2 的 promoted idea、Method/Plan、gap、evidence、mechanisms、cross-edges；不重新跑 P1/P2。
- Editor 生成中文 Proposal；每个 claim 必须引用提供的 evidence ID；缺证据进入 unknowns。
- Final Reviewer 独立检查可读性/可追溯性/grounding/falsifiability；**incomplete 不能被改成 accepted**。
- 输出 `proposal.md` + `proposal.json`，包含 claim–evidence 追溯表和证据来源表。
- 11 个 CLI 命令：`run/status/export/show/review/tree/ledger/claims/sources/rubrics/rubric-learn`。

## 3. Live 结果

| 项 | 值 |
|---|---|
| 标题 | 在统一 TensoRF 骨干上以 2×2 因子实验分离多视角 CLIP 平滑与 patch 级选择的 3D 开放词表分割研究 |
| claims | 12，全部带 evidence ID |
| evidence | 6 条 |
| Final Review | `accepted_with_limits` |
| scores | readability 5 / traceability 5 / grounding 4 / falsifiability 5 |
| Rubric | v1，14 项全部评分 |
| calls | 5（editor + review/re-review + rubric evaluation） |
| cost | 14,144 微美元 |
| unknown / not_sent | 0 / 0 |
| revision | live 首轮 accepted_with_limits，未触发修订；revision/re-review 有测试 |

Proposal 内容包括：Problem、Gap、Idea、Method、Validation、Risks、Unknowns、Claim–证据追溯、证据来源、Final Review、限制。

## 4. 验收对照

| 条件 | 状态 | 说明 |
|---|---|---|
| 一份可读 Proposal | 通过 | 中文 Markdown |
| 人或检查器能回答证据/验证/反证 | 通过 | claim 表 + validation/falsifier + unknowns |
| 无 fake acceptance | 通过 | incomplete 强制不能 accepted；有测试 |
| 费用/unknown/分支记录完整 | 通过 | P3 5 calls，14,144；P2 分支/statepoint 保留 |
| P3 只做可读性/可追溯性 | 通过 | 不宣称科学有效性 |
| P3 测试 | 16 passed | Editor/Reviewer/14 Rubrics/incomplete/reject/revision/CLI |

## 5. 动态 Rubric 设计（已搭好控制面，未自动激活）

- v1 是冻结标准，不能原地修改；新版本通过 `rubric_versions`/`rubric_proposals` 追加。
- 每次 P3 review 产生 `rubric_evaluations` 和 `rubric_observations`；`rubric-learn` 在观测足够时提出 focus criteria，不会自动改标准。
- 新版本必须带 supporting runs 和 held-out validation，经 `activate()` 显式激活；旧版本 retired 但保留。
- `scope_key` 预留 topic/condition 级 rubric assignment；当前只有 `default`。

## 6. 限制

- live 首轮 accepted_with_limits，未触发“1 次修订 + 1 次复审”。
- 14 Rubrics v1 已全部评分；动态 learner 只有 1 个 observation，尚无候选版本。
- 6 条 evidence 支撑 12 条 claims，部分 claim 是综合陈述；Final Reviewer 检查了对应关系，但这不是同行评审。
- 5 篇本地论文、每篇 3 个 section；不是系统综述。
- 没有实验；Method/Validation 是 prospective。
- 全量旧测试套件仍不绿（旧 `science_repository`），P3 只声明定向测试。

## 7. 回滚

- 代码回滚：`git revert <P3 commits>`。
- 数据回滚：P3 只追加 `p3_*` 表/`jobs.phase='p3'`；P1/P2 evidence、branch、费用未改写。
- 不删除 Proposal/Review/失败记录。

## 8. 下一入口

- **P4 不启动。** P4 是可选能力：人工盲评/baseline、JEV、memory、外部评委、真实实验、Study/Reporting。
- 若进入 P4，每项单独授权、单独预算、单独验收，不自动并入主线。
