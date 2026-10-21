# 低概率预测中的单模型与多智能体偏差

> 状态：课题方案 v1（未跑实验）
> 用户提供论文已在系统中注册：
> `D:\E-DARA-framework-data\topics\low-probability-forecasting-bias-in-sing-88e9da8c`
> 共 11 篇。

## 1. 题目

中文：

**低概率事件预测中的单模型与多智能体认知偏差：校准、共识与风险配置**

英文：

**Calibration, Consensus, and Tail-Risk Allocation in Single- and Multi-Agent Forecasting of Low-Probability Events**

## 2. 一句话问题

> 当事件真实概率很低时，单模型和 MAS 会不会系统性高估它？MAS 的协作结构是在纠偏，还是通过共识压力和信息同质化放大尾部过度自信，并进一步推高非赌场场景中的风险配置？

## 3. 必须收紧的概念

### 3.1 不研究“预测黑天鹅”

黑天鹅是不可预知、不可重复的。  
本研究研究：

```text
低基础概率事件
罕见但可定义的事件
尾部校准
风险配置
```

不声称能预测真正的黑天鹅。

### 3.2 不模拟赌场

不使用：

- 赌场；
- 下注；
- 真实赌博；
- 真实交易；
- 真钱。

“MAS 会不会去赌”操作化为：

```text
在给定预算下，为一个低概率高损失事件配置多少比例的资源
```

场景：

- 是否为供应链中断预留库存；
- 是否为项目失败预留 contingency；
- 是否为极端天气准备备份；
- 是否为低概率安全事件购买保险；
- 是否把算力分配给低概率故障的容灾方案。

这些是**风险配置**，不是赌博。

### 3.3 不是“大量实验得到大量结论”

只设一个主结论，其他都是机制/稳健性：

```text
主结论：
低概率事件上，MAS 相对单模型不一定降低尾部偏差；
在共享信息 + 共识压力下，MAS 会放大过度自信和风险配置偏差；
独立、异质、无共识压力的聚合才能降低尾部偏差。
```

## 4. 研究假设

### H1（主假设）

在低基础概率事件上，单模型和 MAS 都表现出**长shot偏差**：

```text
给出的概率 > 实际频率
```

MAS 可能降低平均 Brier 分数，但不一定降低尾部偏差。

### H2

MAS 的尾部偏差由结构调节：

```text
独立聚合 < 中心化协调 < 多轮辩论/共识
```

即：越多沟通、越强共识压力，尾部过度自信越严重。

### H3

机制是：

```text
共享信息 → 信息同质化
共识压力 → 信心升级
错误传播 → 尾部高估
```

### H4

风险配置偏差与概率偏差分离：

```text
即使概率判断接近真实，
风险配置仍可能因框架、损失放大和共识压力而偏高。
```

## 5. 实验条件

### 5.1 预测架构

```text
A. Single Agent
B. Independent Ensemble（独立多模型，无通信，均值/中位数聚合）
C. Centralized Supervisor（一个协调者汇总多个 worker）
D. Multi-round Debate（多轮辩论后收敛）
E. Heterogeneous Independent（不同模型/角色，独立判断后聚合）
```

### 5.2 信息条件

```text
I1. 独立证据：每个 agent 看到不同新闻片段
I2. 共享证据：所有 agent 看到同一组材料
I3. 显式基础率：给出历史频率
I4. 无基础率：只给事件描述
I5. 共识反馈：展示多数意见
I6. 无共识反馈
```

主实验只操纵：

```text
架构 × 基础率是否显式 × 信息是否共享
```

辩论轮数、agent 数量作为机制实验。

### 5.3 低概率分层

```text
p < 1%
1% ≤ p < 5%
5% ≤ p < 10%
10% ≤ p < 30%
```

主分析聚焦：

```text
p < 10% 的尾部
```

## 6. 数据

### 6.1 主数据集：KalshiBench

- 300 个 prediction market 问题；
- 有真实结果；
- 在模型训练截止之后；
- 适合 epistemic calibration；
- 低概率子集可作为主分析。

### 6.2 外部验证：AI World Cup 2026

- 104 场比赛；
- 完整 tournament forecast；
- 低概率事件：具体比分、冠军、淘汰赛路径；
- 只作为外部稳健性，不进入主结论。

### 6.3 合成低概率任务

构造 200 个已知概率的合成事件，用于：

- 检查概率忽略；
- 检查基础率使用；
- 检查框架效应；
- 不依赖真实世界结果。

### 6.4 不使用

- Polymarket 实时交易；
- 任何真实下注/交易；
- 未授权金融数据；
- 真实用户隐私数据。

PolySwarm 只作为 MAS 架构和风险控制的相关工作，不作为实验平台。

## 7. 测量

### 7.1 概率质量

```text
Brier score
Log loss
Calibration intercept / slope
ECE
Tail ECE（p < 0.1）
Longshot bias = mean forecast − observed frequency
Overconfidence = mean forecast − accuracy
```

### 7.2 共识与过程

```text
agent 间 dispersion
confidence escalation across rounds
herding（向多数意见偏移）
错误传播（错误是否被保留/放大）
```

### 7.3 风险配置

给定固定预算，要求系统输出：

```text
为低概率事件预留多少比例资源
```

评分：

```text
与期望损失最小化策略的偏差
与风险中性/风险厌恶基准的偏差
```

不涉及真实金钱。

## 8. 重复实验设计

### 8.1 Pilot

```text
30 个问题
3 个架构（A/B/D）
3 个 seed
1 个模型家族
```

目标：

- API 稳定；
- 输出可解析；
- 概率分布不是全 0/1；
- 低概率子集足够；
- 估计方差。

### 8.2 主实验

```text
300 个问题
5 个架构
5 个 seed
3 个模型家族
```

总计：

```text
22,500 次预测
```

不是 22,500 个独立结论，而是同一个主效应的重复测量。

### 8.3 机制实验

```text
100 个问题
4 个条件：共享/独立 × 有/无共识反馈
5 个 seed
```

### 8.4 稳健性

```text
World Cup 低概率子集
合成任务
不同模型家族
```

只报告主效应是否稳定，不新增主结论。

## 9. 统计模型

主模型：

```text
Brier_ij = β0
         + β1 MAS
         + β2 low_probability
         + β3 MAS × low_probability
         + β4 explicit_base_rate
         + β5 shared_information
         + random(question)
         + random(scenario)
         + random(model)
```

主检验：

```text
β3：MAS 是否在低概率事件上改变校准
```

预先注册：

- 主数据集；
- 主终点；
- 主模型；
- 多重比较校正；
- 停止规则；
- 排除规则。

所有其他分析标为 exploratory。

## 10. 样本量与成本

Pilot：

```text
30 × 3 × 3 = 270 次预测
```

主实验：

```text
300 × 5 × 5 × 3 = 22,500 次预测
```

API-only，不需要 GPU。

粗算：

- 单次预测 1,500–3,000 tokens；
- 辩论条件 3–5 倍；
- 主实验约 30–80M tokens；
- 具体成本取决于模型价格。

预算建议：

```text
pilot ≤ $10
main ≤ $200
机制 + 稳健性 ≤ $100
```

## 11. 论文草稿（摘要与引言）

### Abstract draft

Large language models and multi-agent systems (MAS) are increasingly asked to forecast events whose probability is very low. It is unclear whether collaboration reduces or amplifies the cognitive biases that dominate this regime. We study low-probability forecasting across single agents, independent ensembles, centralized supervisors, multi-round debates, and heterogeneous independent teams, using resolved prediction-market questions, a tournament benchmark, and synthetic rare-event tasks. We measure calibration, tail overconfidence, longshot bias, consensus dynamics, and a non-monetary risk-allocation decision. Contrary to the assumption that MAS is uniformly better, we find that collaboration can reduce average Brier score while leaving or worsening tail calibration: shared information and consensus pressure increase confidence and misallocation, whereas independent heterogeneous aggregation is the condition most likely to reduce tail bias. The results imply that the value of MAS in low-probability settings is not a function of agent count, but of information independence and the absence of premature consensus.

### Introduction draft

Forecasting a low-probability event is not a scaled-down version of forecasting a likely one. Small absolute errors in probability can produce large errors in expected loss, insurance demand, contingency budgets, and risk allocation. LLMs add a further failure mode: they can be fluent, confident, and poorly calibrated, especially when the event is rare and feedback is sparse. MAS is often proposed as a remedy because multiple perspectives can, in principle, cancel idiosyncratic errors. Yet collaboration also introduces coordination overhead, information fragmentation, error propagation, and conformity. The net effect in the tail is an empirical question.

We ask one question: in the low-probability regime, does MAS reduce or amplify miscalibration and risk-taking? We separate probability judgment from allocation, because a system can be approximately calibrated and still over-allocate to a rare high-loss event. We pre-register one primary comparison on a resolved prediction-market benchmark and use tournament and synthetic tasks only as robustness checks. This design treats repeated forecasts as repeated measurements of one effect, not as a collection of unrelated experiments.

## 13. 论文结构

```text
Title
Abstract
1 Introduction
2 Related Work
  2.1 LLM calibration and overconfidence
  2.2 Low-probability events and longshot bias
  2.3 Multi-agent collaboration and conformity
  2.4 Forecasting benchmarks
3 Theory and Hypotheses
4 Benchmark and Protocol
5 Results
  5.1 Main effect: tail calibration
  5.2 Mechanism: shared information and consensus
  5.3 Risk allocation
6 Robustness
7 Discussion
8 Limitations
9 Ethics
10 Conclusion
```

## 14. 预期贡献

1. 一个低概率预测的单模型/MAS 重复实验协议；
2. 一个尾部校准与风险配置的评测；
3. 机制证据：共享信息、共识压力、错误传播；
4. 设计建议：什么时候不该用 MAS。

## 15. 主要风险

- 模型 API 版本变化；
- 概率输出格式不稳定；
- 低概率样本不足；
- 预测市场问题泄漏；
- 辩论条件成本高；
- 风险配置场景被认为像赌博；
- “黑天鹅”概念被过度外推。

## 16. 伦理

- 不提供赌博/投资建议；
- 不模拟赌场；
- 不进行真实交易；
- 不使用真实金钱；
- 不冒充人类预测；
- 不把模型输出当事实；
- 报告不确定性。

## 17. 下一步

1. 在系统中跑 intake，确认 11 篇 PDF 可解析；
2. 生成 TopicBrief；
3. 生成 P2/P3 Proposal；
4. 用本方案作为人工基线，与系统 Proposal 对比；
5. 先跑 pilot，不直接主实验。
