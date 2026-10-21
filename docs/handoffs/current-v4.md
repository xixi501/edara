# 当前正式版本 v4

> 状态：**current canonical；停止生成 v5。**
> Workspace：`D:/E-DARA-framework-data/bench-rows/scout-row-6215-v3`
> 日期：2026-10-21
> Manifest：[current-v4-20261021.json](../evaluation/manifests/current-v4-20261021.json)

## 1. 为什么 v4 是当前版本

v4 是最后一次真实 auto-supplement 后的版本：

```text
8 papers / 38 corpus evidence
→ targeted retarget
→ P3 v4
→ P4b v4
```

它不一定“科学上最好”，但是当前**证据、P2 图、Proposal、P4b 最一致**的版本。

## 2. 当前内容

```text
proposal: p3prop-13a3357553925f6b93a44e42
claims: 9
unknowns: 7
review: accepted_with_limits
scores: 5 / 4 / 5 / 4
```

P4b：

```text
B1: 0.833
B2: 1.0
B3: 1.0
verdict: provisional_positive
human_eval: deferred
```

## 3. 历史版本

```text
v1: p3prop-ab787710d78f434b1666d05c
v2: p3prop-f198ee53d81d6a02ecfcca98
v3: p3prop-15be88fc01beee6880122ba8
```

文件：

```text
proposal_v1.md/json
proposal_v2.md/json
proposal_v3.md/json
p4b_baseline_report_v1..v3.md/json
```

历史版本只用于追溯，不再作为当前入口。

## 4. 当前明确不做

- 不再生成 v5；
- 不再跑人工审阅；
- 不再补 topic；
- 不再为了 P4b 分数跑模型；
- 不启动 P4c，除非有真实实验资源。

## 5. 下一步工程

1. 一条命令恢复 P2 → P3/P4b（`edara-flow`，已 fake 验证）；
2. UI 只围绕 v4；
3. 可选 runner 控制面。

## 6. 版本锁与 Policy

- 新 P3 版本需要显式 `--allow-new-version`；
- `edara-policy plan` 当前返回 `stop`；
- 误入硬件论文已 quarantine，evidence 保留但 UI/P2 排除。

## 7. PolicyLoop

- DeepSeek 决策，GLM 审计高风险动作；
- live v4：`policy-6ba68f4e9a204d6f` → `stop`，无 dispatch；
- shadow stale-P3：`policy-d3f07efc5602459c` → p3 → p4b → stop；
- 详见 [policy-v1](policy-v1.md)。

## 8. UI 版本与 Policy

UI 新增：

- `Versions`：v1–v4 当前/历史；
- Overview `Policy next action`：当前返回 `stop`。

## 8. 一条命令

```bash
edara-flow run   --workspace D:/E-DARA-framework-data/bench-rows/scout-row-6215-v3   --mode fake
```

`edara-flow run` 只恢复已有 P2 之后的 P3/P4b。  
`edara-flow full` 可从 raw row 跑 P2→P3→P4b；auto-supplement 路径已实现但未端到端验证。

## 7. 边界

> v4 是当前系统版本，不是科学结论。

- 没有人类盲评；
- 没有真实实验；
- P4b 是 model judge；
- 只能用于系统研究和后续实验设计，不能对外宣称科学有效性。
