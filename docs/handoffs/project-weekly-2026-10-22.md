# E-DARA 项目周报与交接文档

日期：2026-10-22  
分支：`codex/framework-migration`  
HEAD：`5cc4b7a`  
用途：供老师阅读，以及供另一个对话在阅读后对齐当前真实进度。

> 本文只陈述已经发生的事实。工程通过、流程完成、科学有效是三件不同的事，本文分别标注。

---

## 1. 项目目标

E-DARA 目标是构建一个证据驱动的自主科研智能体：

```text
用户 topic
→ 自动拆分研究问题
→ 文献检索与证据准入
→ 候选 Idea / Method
→ 独立审核与选择
→ Proposal
→ 实验计划与执行
→ 结果审核
```

当前阶段先验证：

```text
Topic → Proposal
```

实验执行（R5）暂停扩展，作为后续阶段。

---

## 2. 本周完成的工作

### 2.1 R5 实验层补验

完成的工作：

- 修复 `EnvironmentService.prepare()` 独立调用时未初始化 `experiment_environments` schema 的真实缺陷。
- 新增 `EnvironmentService` 直接集成测试：
  - 固定 base image
  - dependency tmpfs 容量
  - wheel 唯一性
  - wheel 路径安全
  - 离线 materialize
  - 不执行宿主安装
- 新增“同 Plan 换 idempotency_key 不得二次执行”的负例。
- 运行了 R5 非浏览器、R5 真实浏览器、R4 workbench 浏览器和全量框架（排除 browser）。

结果：

```text
R5 非浏览器：54 passed / 1 skipped
R5 浏览器：2 passed（Edge）
R4 workbench 浏览器：13 passed（Edge）
框架全量（排除 browser）：637 passed / 1 skipped
```

状态：

```text
R5 仍为 partial_implementation_not_finally_accepted
真实 Docker、live 模型、真实课题启用仍未完成
```

### 2.2 Topic → Proposal 真实运行验证

在新的验证工作区进行了真实模型运行：

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261022-rq1-rq4
```

TopicContract：

```text
rq-1 低概率事件预测中的偏差类型
rq-2 单 agent 过度自信与校准
rq-3 MAS 交互是否放大/缓解偏差
rq-4 MAS 结构与风险配置
```

启动审计：

```text
approve
```

三篇种子论文已暂存并核验 hash：

```text
Language Models (Mostly) Know What They Know
When Two LLMs Debate, Both Think They'll Win
An Empirical Study of Group Conformity in Multi-Agent Systems
```

### 2.3 核心架构修复：ActionIntent + Resolver

本周最重要的设计变化：

```text
之前：模型直接输出 target_version / expected_head / family_id / parent_versions
现在：模型只输出语义 ActionIntent
      系统确定性 resolver 绑定 exact current state
```

新增：

```text
src/edara/framework/policy/intent.py
src/edara/framework/policy/resolver.py
```

模型只输出：

```text
action
artifact_kind
target.selector
reason
expected_information
parameters
```

系统解析：

```text
current_idea
new_idea
selected_idea
current_method
current_proposal
latest_eligible_candidate
staged_document:<sha256>
literature_hit:<id>
```

并自动填充：

```text
target_version
expected_head
family_id
parent_versions
contract_version
mandate_version
observation_id
expected_selection_revision
```

`policy_steps` 新增 `intent_json`，原始 intent 与 resolved decision 分开保存。

### 2.4 审计与事务分离

之前审计会输出：

```text
output_requirements
carried_limits
prerequisites
required_by
progress_assessments
```

这些自然语言内容被当成机器硬前置条件，导致动作反复 `audit_revise`。

本周改为：

```text
LLM audit 只输出：
  verdict
  risk
  reason
  required_changes

机器前置条件由系统根据 action 类型和当前状态生成
```

### 2.5 强制第一步搜索

即使已有用户种子，Policy 的第一次有效科研动作也必须是：

```text
seek_evidence
```

实现：

```text
当前 run 没有成功 seek
→ 从 TopicPlanner 的 query directions 生成 bounded queries
→ 强制 seek_evidence
```

### 2.6 其他修复

- `request_user_input` 不再携带 `target_version/expected_head`。
- `request_user_input` 不再进入行动审计，并作为停止边界。
- 重复 pending request 去重。
- audit prerequisite 从自然语言中提取精确 ID。
- audit 枚举支持中文（拒绝/中等）。
- seek_evidence 自动分配预算。
- 旧的 `needs_resources` search-client 请求已作为“search client configured”关闭。

---

## 3. 当前运行状态

### 3.1 新验证工作区

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261022-rq1-rq4\研究低概率事件预测中的偏差-以及单-agent-与多智能体系统-mas-的交互是-b2cacf58
```

预算：

```text
limit: 20 USD
已结算：约 1.75 USD
剩余：约 18.25 USD
```

### 3.2 实际科研产物

```text
research_versions: 0
evidence: 0
scout_hits: 0
Review: 0
Method: 0
Proposal: 0
```

### 3.3 最新失败

```text
admit_evidence currently requires staged_document:<sha256>
```

在此之前：

```text
step 0 seek_evidence done
step 1 seek_evidence done
step 2 seek_evidence audit_revise
step 3 decide
```

说明：

> 搜索动作已经真正执行过，但返回 0 hits；随后模型选择了不合法的 admit selector，被 resolver 拒绝。

### 3.4 旧验证工作区

旧工作区保留只读：

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261022
```

旧预算已花约 7.1 USD，未清零。

---

## 4. 目前的主要问题

### P0-1 语义意图与内部状态仍未完全分离

虽然 ActionIntent 已经接入，但还需要：

- resolver 覆盖所有 action 的 selector 规则；
- 缺 selector 时触发 intent repair；
- `inspect`、`seek`、`author`、`review`、`select` 分别校验必需字段。

### P0-2 审计已退出机器前置条件，但测试覆盖不足

需要补：

- audit 只输出科学判断；
- 机器前置条件由系统生成；
- audit 失败不再阻塞 seek；
- 旧 requirements 测试更新。

### P0-3 搜索返回 0 hits

`seek_evidence` 已执行，但：

```text
scout_hits = 0
```

需要检查：

- arXiv 查询是否过窄；
- ScoutRunner 是否真正保存 hits；
- `seek_evidence` 结果绑定是否完整；
- 搜索源/网络是否可用。

### P0-4 搜索后动作选择错误

模型在 0 hits 后选择了：

```text
admit_evidence
```

但 selector 不是 `staged_document:<sha256>`。

需要：

- 没有 hits 时明确进入再检索/换查询；
- 有 hits 时用 `literature_hit:<id>`；
- resolver 返回可用 selector，并触发一次 intent repair。

---

## 5. 已经暴露但尚未完全解决的系统性问题

### 5.1 模型被迫承担数据库事务规划

这是本周的核心发现。

模型不擅长：

```text
当前 head 是哪个
family 属于哪个 artifact
parent_versions 如何形成链
```

正确分工应是：

```text
模型：科研意图
系统：exact state binding
```

### 5.2 审计和事务耦合

之前 LLM audit 生成自然语言前置条件，系统当硬约束。

本周已经分离，但仍需清理旧路径和测试。

### 5.3 缺少真实模型输出的离线回放

当前测试仍以合规 fixture 为主。

需要从真实 `calls` 中提取失败样本，建立离线 replay：

```text
raw output
→ normalizer
→ resolver
→ validator
```

通过前不再用 live 预算发现 schema。

### 5.4 上下文与范围

之前 6 RQ + 完整 packet 导致 author 上下文超限。

新 workspace 已缩小到 4 个 RQ，但仍需观察 author 阶段。

---

## 6. 当前代码改动

主要文件：

```text
src/edara/framework/policy/intent.py
src/edara/framework/policy/resolver.py
src/edara/framework/policy/model.py
src/edara/framework/policy/loop.py
src/edara/framework/policy/db.py
src/edara/framework/policy/bootstrap.py
src/edara/framework/policy/requirements.py
src/edara/framework/provider_compat.py
src/edara/framework/experiments/environment.py
```

测试：

```text
tests/framework/test_provider_normalise.py
tests/framework/test_experiment_environment.py
tests/framework/test_experiment_research.py
```

工作树状态：

```text
HEAD 5cc4b7a
大量 R1–R5 和本次修复仍是未提交修改
```

没有 commit，没有 push。

---

## 7. 本周测试汇总

### R5

```text
54 passed / 1 skipped（R5 非浏览器）
2 passed（R5 浏览器）
13 passed（R4 workbench 浏览器）
637 passed / 1 skipped（框架全量，排除 browser）
```

### Policy / ActionIntent

```text
40 passed（policy loop / actions / research loop）
25 passed（requirements / loop / provider normalize）
```

### 说明

这些是工程回归结果，不代表：

```text
搜索一定可用
Proposal 一定科学有效
实验结论成立
```

---

## 8. 下一步计划

### 第一步：修搜索 0 hits

- 检查 `seek_evidence` 实际查询和 ScoutRunner 输出。
- 确认 arXiv 查询是否有结果。
- 确认 hits 是否写入 `scout_hits`。
- 如果 0 hits，调整查询或搜索源，不修改科研 Gate。

### 第二步：修 admit selector

- 有 literature hit 时，resolver 支持 `literature_hit:<id>`。
- 有 staged upload 时，必须使用 `staged_document:<sha256>`。
- 缺失/非法 selector → `invalid_intent` + 可用 selector，不直接 invalid。

### 第三步：补 resolver 测试

覆盖：

```text
inspect
seek_evidence
admit_evidence
author_artifact
review_version
select_candidate
conclude
request_user_input
```

### 第四步：离线回放真实失败样本

从当前 workspace 的 calls/policy_steps 提取：

```text
extra field
中文枚举
stale target
family conflict
parent chain
request_user_input
audit requirements
```

### 第五步：继续 live 薄切片

只在离线通过后，用新 workspace 剩余预算继续：

```text
search
→ admit
→ evidence
→ Idea
→ Method
→ Proposal
```

---

## 9. 需要老师/后续对话知道的事实

1. 本周不是“模型不会科研”，而是系统接口设计暴露了根本问题：

   ```text
   模型被要求输出数据库内部状态
   ```

2. 已经完成的架构方向是正确的：

   ```text
   ActionIntent + Resolver
   Audit 与事务分离
   ```

3. 但还没有跑通 Topic→Proposal：

   ```text
   0 evidence
   0 hits
   0 Proposal
   ```

4. 当前不应再重复“换一个 run 试试”。

   应该先修：

   ```text
   搜索 0 hits
   admit selector
   resolver 覆盖
   离线回放
   ```

5. 所有真实调用、费用、失败和历史都保留，没有删除、没有重写。

---

## 10. 一句话总结

> 本周完成了 R5 的补验，并把 Topic→Proposal 的核心接口从“模型直接输出数据库 ID”改为“模型输出语义意图、系统确定性绑定”。这是正确的架构方向，但真实闭环仍未完成：搜索已执行但 0 hits，随后 admit selector 失败，尚无 evidence 和 Proposal。下一步应先修搜索与 selector，而不是继续扩大功能或开新 run。
