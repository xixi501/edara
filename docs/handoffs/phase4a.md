# Phase 4a 交接：自动 Rubric 演化实验（无人工盲评）

> 状态：**P4a 自动代理实验完成；v2 被拒绝；v3 仅在 sandbox 激活；default 保持 v1；人工盲评 deferred；P4b/P4c/P5 未启动。**
> 日期：2026-10-20
> 代码提交：`120bac5`（P4a 主体）、`cfce2cd`（v3 candidate/prior gate）
> 工作区：`runtime-data/p2-local-20261020-01`
> P4a 花费：**44,818 微美元**（cap 1,000,000）
> P1+P2+P3+P4a 合计：**152,832 微美元**

## 1. 实验目的

验证 rubric 能否通过自动信号迭代，而不依赖人工盲评：

- v1：14 项冻结标准；
- v2 candidate：v1 + `trc-01`，15 项；
- v3 candidate：v2 + `cal-01` + `unk-01`，17 项；
- 对同一 Proposal 生成 6 个受控变体；
- 独立 GLM judge 在 v1/v2/v3 下逐项评分；
- 严格 gate：候选不能在任何变体上退步，至少一个进步，base 保持干净；
- 新候选还要与上一候选逐变体比较，不能只看 v1；
- 只有通过才允许 sandbox 激活；default 永远不自动改。

## 2. v2：失败

| variant | v1 weak | v2 weak |
|---|---|---|
| base | 0 | 0 |
| no_evidence | 2 | 2 |
| no_validation | 0 | 2 |
| no_unknowns | 0 | 0 |
| vague_idea | 0 | 0 |
| overclaim | 2 | 1 |

v2 在 `overclaim` 上退步（2 → 1），被严格 gate 拒绝；v2 保持 draft。

## 3. v3：通过 sandbox gate

v3 新增：

- `cal-01`：未运行结果不得写成已证明；
- `unk-01`：unknowns 完整性；
- 强化 `trc-01`。

| variant | v1 weak | prior v2 weak | v3 weak |
|---|---|---|---|
| base | 0 | 0 | 0 |
| no_evidence | 0 | 2 | 2 |
| no_validation | 2 | 2 | 2 |
| no_unknowns | 1 | 0 | 1 |
| vague_idea | 0 | 0 | 0 |
| overclaim | 2 | 1 | 2 |

结果：

- v3 相对 v2：`no_unknowns` 0→1，`overclaim` 1→2；
- v3 相对 v1：`no_evidence` 0→2，`no_unknowns` 1（v1 也有 1）；
- `vague_idea` 仍没有区分度；
- 严格 gate 通过（无回归、至少一项改进、base 干净）。

最终：

| 项 | 值 |
|---|---|
| v1 | active，default |
| v2 | draft，拒绝 |
| v3 | `v9f02f29403a3`，active in sandbox |
| default assignment | `v1` |
| sandbox assignment | `v3` |
| human eval | deferred |
| P4a calls | 24 |
| P4a cost | 44,818 微美元 |
| P4a tests | 3 passed |
| report | `p4a_rubric_report_v3.md/json` |

## 4. 结论

- 自动代理可以发现 `no_evidence`、`no_unknowns`、`overclaim` 的部分退化；
- v3 比 v2 好，但仍不能识别 `vague_idea`；
- 因此只在 sandbox 启用 v3，default 仍是 v1；
- 自动 proxy 不等于人评，人工盲评仍 deferred；
- 这是“自动候选 + 严格 gate”的成功路径，不是科学有效性证明。

## 5. 下一步

1. **保持 default v1，sandbox v3**，等待人工盲评或多 topic 数据；
2. 若要继续自动迭代，下一步应针对 `vague_idea` 增加“可操作反证条件”的锚点，形成 v4；
3. 人工盲评有 3–5 个 topic 后，才能把 sandbox 结果提升为 default；
4. P4b/P4c/P5 未启动。

## 6. 回滚

- `edara-p4a` 只追加 `p4a_*` 表、rubric candidate/assignments、report；
- v2/v3 都保留；default v1 不变；
- 不删除 judge 记录/失败/费用。
