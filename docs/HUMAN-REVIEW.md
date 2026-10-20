# 人工审阅 v1–v4 Proposal

> 目的：判断 Proposal 是否**可执行、可追溯、值得进入实验**，不是判断它“科学上正确”。
> 对象：`D:/E-DARA-framework-data/bench-rows/scout-row-6215-v3`
> 对应文档：[row-6215 完整流程](handoffs/full-flow-row-6215.md)

## 1. 先明确边界

人工审阅不能证明：

- Proposal 的结论正确；
- 方法优于现有工作；
- 实验一定成功。

人工审阅只能判断：

- 问题/缺口是否清楚；
- claim 是否有 evidence 支持；
- 方法是否可执行；
- 验证是否有可反证条件；
- 风险/unknowns 是否被诚实暴露；
- 是否值得进入实验或 P4c。

## 2. 准备材料

### Proposal

```text
proposal_v1.md
proposal_v2.md
proposal_v3.md
proposal.md          # v4（当前）
```

JSON：

```text
proposal_v1.json
proposal_v2.json
proposal_v3.json
proposal.json
```

### P4b

```text
p4b_baseline_report_v1.md/json
p4b_baseline_report_v2.md/json
p4b_baseline_report_v3.md/json
p4b_baseline_report.md/json      # v4
```

### 证据与图

- `research.db`
- `proposal.md` 的 Claim–证据追溯表
- UI 的 `Evidence`、`References`、`Baseline` 页

## 3. 盲评做法

至少 2 名审阅者；如果只有 1 人，至少做一次**延迟重读**。

1. 把 v1–v4 重命名为 A/B/C/D，随机顺序；
2. 审阅者不看版本号、P4b verdict、Final Reviewer 分数；
3. 先独立读 Proposal，不先看模型评分；
4. 再查 evidence；
5. 最后看 P4b 和 14 Rubrics，记录是否被说服；
6. 两名审阅者独立打分，再合并分歧。

单盲不够；至少做到“审阅者不知道哪个版本对应哪个模型/阶段”。

## 4. 每版评审表

建议每个版本记录：

```text
版本代码：A/B/C/D
审阅者：
日期：
阅读用时：

1. 问题是否清楚？            1–5
2. Gap 是否由证据推出？       1–5
3. Idea 是否只是重新命名？    1–5
4. Method 是否可执行？        1–5
5. Validation 是否有对照？    1–5
6. 是否有可反证条件？         1–5
7. Claim–evidence 是否一致？  1–5
8. Unknowns/risks 是否诚实？  1–5
9. 是否值得进入实验？         1–5
10. 是否推荐继续？            yes / revise / no

致命问题（有/无）：
- 无证据 claim
- 方法不可执行
- 验证不可反证
- 资源/数据不存在
- 结论超出证据
- 其他：

一句话结论：
最需要修的地方：
```

## 5. 重点检查

### A. Claim–evidence

逐条抽查，不要只看覆盖率：

- claim 是否真的由 quote 支持；
- quote 是否来自对应 paper；
- 是否把“相关”写成“因果”；
- 是否把“设计假设”写成“已观察结果”。

### B. Method 可执行性

- 数据集是否可获得；
- 基线是否可实现；
- 计算预算是否现实；
- 失败/降级路径是否存在。

### C. 验证可反证性

- 指标是否明确；
- 比较对象是否明确；
- 什么结果会否定假设；
- 阈值是否可操作。

### D. 风险与 unknowns

- 是否承认关键未知；
- 是否把 unknown 藏在 limitation 里；
- 是否有缓解方案。

## 6. 判定标准

### `accept_for_execution`

- 没有致命无证据 claim；
- 方法可执行；
- 有明确 falsifier；
- unknowns 可接受；
- 值得进入实验/P4c。

### `revise`

- 方向可保留；
- 但有 1–3 个可修问题；
- 需要新一轮 Proposal 修订。

### `reject`

- 核心 claim 无证据；
- 方法不可执行；
- 验证不可反证；
- 或只是已知工作的重命名。

## 7. 用 UI 记录

```bash
edara-ui --workspace D:/E-DARA-framework-data/bench-rows/scout-row-6215-v3 --port 8765
```

打开：

```text
http://127.0.0.1:8765
```

审阅：

- `Proposal`：读完整 Proposal；
- `Evidence`：抽查 evidence；
- `References`：区分 reference 与 evidence；
- `Baseline`：看 P4b；
- `Rubrics`：看 14 项评分，但不要被它锚定；
- `Ledger`：看费用/调用。

动作：

- `approve_proposal`
- `reject_proposal`
- `request_revision`
- `annotate`

每个动作都要写 actor 和 reason；会写入 append-only `ui_human_actions`。

注意：UI 只显示当前 v4；v1–v3 用文件审阅。不要用 UI 动作改历史 Proposal。

## 8. 归档结果

建议输出：

```text
evaluation/human-review/row-6215-20261021/
  reviewer-1.csv
  reviewer-2.csv
  adjudication.md
```

记录：

- 盲评映射（谁是 A/B/C/D）；
- 每版分数；
- 分歧；
- 最终判定；
- 是否进入 P4c。

## 9. 最重要的原则

> 人工审阅不是给模型打分，而是决定：  
> **这篇 Proposal 是否值得花真实实验资源去验证。**

如果审阅者无法回答“什么结果会否定它”，就不应进入实验。
