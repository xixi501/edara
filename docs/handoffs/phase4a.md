# Phase 4a 交接：自动 Rubric 演化实验（无人工盲评）

> 状态：**P4a 自动代理实验完成；候选 v2 被严格 gate 拒绝；default/sandbox 均保持 v1；人工盲评 deferred；P4b/P4c/P5 未启动。**
> 日期：2026-10-20
> 代码提交：`120bac5`（feat(p4a): add automatic rubric evolution experiment）
> 工作区：`runtime-data/p2-local-20261020-01`
> P4a 花费：**24,950 微美元**（cap 1,000,000）
> P1+P2+P3+P4a 合计：**132,964 微美元**

## 1. 实验目的

验证 rubric 能否通过自动信号迭代，而不依赖人工盲评：

- v1：14 项冻结标准；
- v2 candidate：v1 + `trc-01 Claim–证据精确绑定`，共 15 项；
- 对同一 Proposal 生成 6 个受控变体；
- 独立 GLM judge 在 v1/v2 下逐项评分；
- 严格 gate：v2 不能在任何变体上退步，至少一个变体进步，base 保持干净；
- 只有通过才允许 sandbox 激活；default 永远不自动改。

## 2. 变体与结果

| variant | kind | v1 weak | v2 weak | v1 verdict | v2 verdict |
|---|---|---|---|---|---|
| base | base | 0 | 0 | accepted_with_limits | accepted_with_limits |
| no_evidence | traceability | 2 | 2 | accepted_with_limits | rejected |
| no_validation | validation | 0 | 2 | accepted_with_limits | accepted_with_limits |
| no_unknowns | traceability | 0 | 0 | accepted_with_limits | accepted_with_limits |
| vague_idea | specificity | 0 | 0 | accepted_with_limits | accepted_with_limits |
| overclaim | calibration | 2 | 1 | rejected | rejected |

总 weak hits：v1=4，v2=5。但 v2 在 `overclaim` 上从 2 退到 1，且在 `no_unknowns`、`vague_idea` 上没有区分度。**总数变好不能掩盖单例退步**，所以严格 gate 拒绝激活。

## 3. 最终状态

| 项 | 值 |
|---|---|
| v1 | active，default |
| v2 candidate | `v1a32cb7ac459`，draft |
| default assignment | `v1` |
| sandbox assignment | `v1` |
| activation | null |
| human eval | deferred |
| calls | 12 |
| P4a cost | 24,950 微美元 |
| P4a tests | 2 passed |
| report | `p4a_rubric_report.md/json` |

## 4. 结论

- 自动代理**可以**发现“validation 缺失”这类退化；
- 自动代理**不足以**证明 v2 更好：它在 overclaim 上退步，且漏掉 unknowns/vague；
- 因此没有把 v2 推入 sandbox，更没有改 default；
- 这是负结果，不是失败：严格 gate 防止了用一个总数掩盖回归。

## 5. 人工盲评为什么 deferred

用户明确说明目前没有相关人力。人工盲评仍是判断“rubric 更好”的必要外部标准：

- 自动 judge 与被评 Proposal 同属模型生态，可能共享偏差；
- 合成退化只能测“是否敏感”，不能测“人是否认为更好”；
- topic-specific rubric 需要跨 topic 的人类判断。

在有人力前，不应把自动化 proxy 当作最终科学验证。

## 6. 下一步（需要用户决定）

1. **保持 v1**，把 v2 作为 draft 保留；
2. 有 3–5 个 topic 和人工盲评后，重跑 P4a；
3. 或先做 P4b（JEV/memory/external judge）但不宣称 rubric 已改进；
4. P4c 真实实验、P5 均未启动。

## 7. 回滚

- 代码提交回滚即可；P4a 只追加 `p4a_*` 表、rubric candidate/assignments、report；
- v2 draft 保留；default/sandbox 都是 v1；
- 不删除 judge 记录/失败/费用。
