# Clean Topic Review（2026-10-21）

> 审查对象：`clean-execution-feedback-code-generation-45c808f6`
> 结论：**流程闭环成功；Proposal 仍是 `accepted_with_limits` 的设计草稿，不能直接进入实验。**
> 完整 Proposal：[proposal.md](D:/E-DARA-framework-data/bench-rows/topics/clean-execution-feedback-code-generation-45c808f6/proposal.md)
> Evidence Map：[evidence_map.md](D:/E-DARA-framework-data/bench-rows/topics/clean-execution-feedback-code-generation-45c808f6/evidence_map.md)

## 1. Topic

```text
clean execution feedback for code generation evaluation
```

Topic Brief：

- scope：执行反馈、执行基准、反馈驱动修复、干净评测协议；
- 6 个查询方向：执行基准、反馈修复、污染/泄漏、测试充分性、沙箱可复现、LLM-as-judge 对比；
- min_papers=3，max_papers=11。

## 2. Corpus（11 篇）

上传 seed：

1. Feedback Over Form
2. Toward Secure Code Generation
3. Revisit Self-Debugging with Self-Generated Tests
4. InterCode
5. Towards Effectively Leveraging Execution Traces
6. RepairAgent

搜索 admission：

7. Scaling Test-Driven Code Generation from Functions to Classes
8. TDD-Agent
9. CodeScope
10. Execution-based Evaluation for Data Science Code Generation Models
11. CodeBenchGen

判断：

- 没有 Hardware SoK、JaCoText 等明显跑题论文；
- 但 5 篇搜索论文集中在 TDD/类级/执行基准；
- **污染/泄漏、弱测试/flaky、LLM-as-judge 三个方向实际缺失**；
- Coverage Judge 已判 `sufficient=false`；
- P2 是带 `accept_coverage_gap=true` 启动的。

## 3. Evidence Chain

Proposal 的 claim 表引用 6 个 evidence，Evidence 来源表列 7 个（`ev-9de...` 未进入 claim 表）。

| evidence | 来源论文 | 支撑内容 | 审查判断 |
|---|---|---|---|
| ev-24306b3c | Scaling TDD | 类级测试评估方法间交互和整体行为 | 引用准确 |
| ev-de6c4315 | Scaling TDD | ClassEval 类级生成难于函数级 | 引用准确 |
| ev-ce2496d0 | Feedback Over Form | 执行反馈修复运行时错误，很少修复 AssertionError | 引用准确，但只覆盖 1-3B 模型 |
| ev-449ec2c7 | TDD-Agent | 先生成测试，再双轨精化 | 引用准确；**不能证明“原始设定是仓库级”** |
| ev-a7bd200f | TDD-Agent | 10 轮上限 | 引用准确 |
| ev-f108b3de | Scaling TDD | LLM 按自然语言工作流排序方法 | 引用依赖上下文，单句证据偏弱 |
| ev-9de685ea | ExeDS | OutputEM 执行正确性 | 未在 claim 表使用 |

关键问题：

- 14 个 claim 中，真正有经验证据支持的主要是 problem/gap；
- method/validation 里的很多 claim 是**设计主张**，不是 evidence claim；
- “ClassEval-TDD”本身没有证据来源；
- “TDD-Agent 原始设定面向函数/仓库级”没有被引用的 quote 直接支持。

## 4. Proposal 摘要

标题：

```text
类级测试先行双轨精化与集成失败分诊：面向 ClassEval-TDD 的实证方案
```

核心：

- 把 TDD-Agent 的双轨精化迁移到类级；
- 生成方法级 + 类级测试；
- 每轮把失败分诊为运行时失败、断言/集成失败、测试缺陷；
- 三条件：
  - A：整体类生成
  - B：函数级 TDD-Agent
  - C：类级 TDD + 集成失败分诊
- 私有 ClassEval-TDD 测试评分；
- 反证条件、风险、unknown 都写了。

Final Review：

```text
accepted_with_limits
readability 5 / traceability 5 / grounding 4 / falsifiability 4
```

## 5. 我的批判性审查

### 严重问题 1：Topic 漂移

Topic 要的是“干净的 execution feedback 评测”，包括：

- contamination / leakage
- weak / flaky tests
- LLM-as-judge vs execution
- reproducibility

但 Proposal 变成了“类级 TDD + 集成失败分诊”。

这是相关的邻近方向，不是 topic 的直接答案。

更贴合 topic 的 P2 idea 其实已经存在：

- Cross-Proxy Correctness Concordance Audit
- Repeated-Run Reliability Boundary

但 P2 promoted 了 ClassEval-TDD 方向。

**结论：当前 Proposal 不能代表这个 topic 的最佳方向。**

### 严重问题 2：ClassEval-TDD 不存在于证据中

证据只支持：

- ClassEval
- ClassEval 的类级测试
- TDD-Agent

没有证据证明存在一个叫 `ClassEval-TDD` 的 benchmark，也没有私有测试套件、分层、任务规模的来源。

如果这个名字是系统构造的变体，必须明确写成：

```text
ClassEval + TDD-style transformation (new constructed benchmark)
```

并说明构造方法、许可、划分、私有测试来源。

否则实验不可执行。

### 严重问题 3：基线信息不对称

C 使用类级测试；B 只使用函数级测试。

因此 C 的增益可能来自：

- 更多测试信息；
- 类级测试本身；
- 分诊；
- 依赖排序。

不能归因于“分诊”。

Review 已指出 `LIMIT-INFO-ASYMMETRY`，但没有修。

至少需要：

```text
C0: 类级测试 + 无分诊
C1: 类级测试 + 分诊
```

否则只能声称“类级测试+分诊的整体 package”，不能声称分诊独立有效。

### 严重问题 4：Method/Validation 的证据错配

方法设计引用的是“TDD-Agent 描述”“10 轮上限”“类级测试存在”，这些只能支持“设计来源”，不能支持“方法会有效”。

Proposal 的 claim 表把设计选择放进 evidence table，容易被误读为经验支持。

应区分：

```text
empirical claim
design choice
assumption
```

### 严重问题 5：P4b 不能证明科学有效

P4b：

```text
B1 0.833
B2 1.0
B3 1.0
verdict provisional_positive
```

但：

- n=3；
- B1 有 1 tie；
- 自动 judge；
- 没有人工盲评；
- 只比较文本 Proposal，不比较实验结果。

所以只能说：

> 自动 judge 更偏好这份 Proposal。

不能说：

> 方法有效。

### 严重问题 6：Coverage gap 被接受但未进入 Proposal 的限制

Coverage Judge 缺失：

- contamination / leakage
- test adequacy / flaky tests
- alternative judges

Proposal 的 unknowns 没有明确把这些列为“本 Proposal 不覆盖的 topic 维度”。

### 严重问题 7：可复现性细节不足

Proposal 说冻结模型、提示、解码参数、工具集，但没有给：

- 具体模型版本；
- 重复次数；
- 每次运行预算；
- 硬件；
- 私有测试获取方式；
- 统计检验方法。

## 6. 审查结论

```text
流程：通过
可读性：好
可追溯性：好
证据覆盖：不足
Topic 对齐：偏弱
实验可执行性：未成立
科学有效性：未验证
```

我的判断：

> **这是一份结构良好的 Proposal 草稿，但不是可以直接执行的最终研究方案。**

## 7. 必须先修的 5 件事

1. **确认 ClassEval-TDD**：存在则给出处、许可、划分；不存在则明确为构造 benchmark。
2. **增加 C0 基线**：类级测试但无分诊，分离分诊增量。
3. **修 claim 表**：区分 empirical evidence 与 design choice，删除无证据的“原始设定/私有测试”表述。
4. **重选或限定 topic**：要么回到 clean evaluation 方向（Cross-Proxy / Repeated-Run），要么把 topic 明确改为 class-level TDD。
5. **补可复现性**：模型版本、重复次数、预算、私有测试、统计方法。

在这 5 项完成前，不建议跑真实实验，也不建议基于这份 Proposal 生成 v5。
