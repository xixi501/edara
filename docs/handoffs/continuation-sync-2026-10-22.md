# 交接同步：2026-10-22 最新状态

> 这是给“之前参与项目、拥有更完整上下文”的对话使用的同步文档，不是给老师的外部周报。
> 请基于你已有的历史，把本文当作“增量状态”和“当前真实事实”来对齐；不要重新当成新项目。
> 本文只记录事实、决策和未完成项，不把工程通过写成科学结论。

---

## 1. 当前基线

```text
仓库：D:\E-DARA-framework-migration
branch：codex/framework-migration
HEAD：5cc4b7a
工作树：大量未提交修改（约 159 个已修改/未跟踪文件）
commit：没有
push：没有
```

不要 reset、clean、checkout 或从 HEAD 重建工作树。
R5 仍是 partial，未最终验收。

当前没有正在运行的 live Policy 任务。

---

## 2. 本周发生的核心变化

### 2.1 R5 补验完成了一部分

- 修复 `EnvironmentService.prepare()` 独立调用时未初始化 `experiment_environments` schema 的真实缺陷。
- 新增 `test_experiment_environment.py`：
  - 固定 base image
  - dependency tmpfs 容量
  - wheel 唯一性
  - wheel 路径安全
  - 离线 materialize
  - 不执行宿主安装
- 新增同 Plan 换 key 不得二次执行的负例。
- R5 非浏览器：`54 passed / 1 skipped`
- R5 浏览器：`2 passed`
- R4 workbench 浏览器：`13 passed`
- 框架全量（排除 browser）：`637 passed / 1 skipped`
- R5 状态仍为 `partial_implementation_not_finally_accepted`。

详见：

```text
docs/handoffs/r5-verification-2026-10-22.md
docs/handoffs/r1-r5-2026-10-22.md 第 11 节
evaluation/manifests/current-capabilities-v1.json
```

### 2.2 真实 Topic→Proposal 运行暴露了接口问题

旧 6 RQ workspace：

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261022
```

运行后：

```text
research_versions: 2（Idea）
evidence: 0
scout_hits: 0
Proposal: 无
已花：约 7.1 USD
```

用户当时选择了 **B**（literature-only），并把 B 写入了三个 pending request。
但旧 workspace 的状态已经被重复请求、失败审计和多轮绑定错误污染。

### 2.3 用户后来选择 A：缩小到 rq-1 到 rq-4

新 workspace：

```text
D:\E-DARA-framework-data\verification\topic-to-proposal-20261022-rq1-rq4
```

TopicContract：

```text
rq-1 低概率事件预测中的偏差类型
rq-2 单 agent 过度自信与校准
rq-3 MAS 交互是否放大/缓解偏差
rq-4 MAS 结构与风险配置
scope_rq_ids = [rq-1, rq-2, rq-3, rq-4]
```

启动审计：

```text
approve
```

三篇种子已暂存：

```text
Language Models (Mostly) Know What They Know
When Two LLMs Debate, Both Think They'll Win
An Empirical Study of Group Conformity in Multi-Agent Systems
```

新预算：

```text
limit: 20,000,000 microUSD
已结算：约 1.75 USD
剩余：约 18.25 USD
```

旧 workspace 和旧预算没有清零。

---

## 3. P0-1：ActionIntent + Resolver

### 3.1 之前的根因

`PolicyDecision` 同时是模型输出和数据库命令，模型被迫输出：

```text
target_version
expected_head
family_id
parent_versions
```

模型只能看到有损 observation，无法可靠知道这些内部状态，导致反复：

```text
target_version 不是当前 head
family_id 不是真实 family
parent_versions 不是合法链
```

### 3.2 新设计

新增：

```text
src/edara/framework/policy/intent.py
src/edara/framework/policy/resolver.py
```

模型现在只输出：

```json
{
  "action": "author_artifact",
  "artifact_kind": "idea",
  "target": {"selector": "current_idea"},
  "reason": "...",
  "expected_information": "...",
  "parameters": {}
}
```

禁止模型输出：

```text
target_version
expected_head
family_id
parent_versions
contract_version
mandate_version
observation_id
expected_selection_revision
required_by
```

resolver 负责绑定：

```text
current_idea
new_idea
selected_idea
current_method
current_proposal
latest_eligible_candidate
staged_document:<sha256>
literature_hit:<id>
evidence:<id>
rq:<id>
problem:<rq_id>
```

`policy_steps` 增加：

```text
intent_json
```

原始 intent 与 resolved decision 分开保存。

### 3.3 已接入

- `PolicyModel.decide()` 返回 `ActionIntent`
- `PolicyLoop` 调 resolver
- audit 同时收到 intent 和 resolved decision
- 旧 exact `PolicyDecision` 仍可用于 replay

测试：

```text
policy loop / actions / research loop：40 passed
```

### 3.4 仍不完整

resolver 还需要补 action-specific 规则：

```text
inspect → exact target
seek_evidence → queries/problem
admit_evidence → staged_document/literature_hit
author_artifact → artifact_kind/parent
review_version/select_candidate → current eligible target
缺 selector → invalid_intent + available selectors
```

当前仍可能报：

```text
inspect requires an exact stored identity
admit_evidence currently requires staged_document:<sha256>
```

---

## 4. P0-2：审计与事务分离

之前 audit 输出：

```text
output_requirements
carried_limits
prerequisites
required_by
progress_assessments
```

这些自然语言被当成机器硬前置条件，导致 seek 反复：

```text
audit_revise → 不搜索 → 再 seek
```

现在：

```text
LLM audit 只输出：
  verdict
  risk
  reason
  required_changes
```

`normalise_audit_decision` 丢弃：

```text
output_requirements
carried_limits
prerequisites
progress_assessments
```

并记录到 normalization report。

测试：

```text
requirements / loop / provider normalize：25 passed
```

注意：

- 这是 P0-2 的第一步。
- 旧的 audit requirements 代码和测试还需要进一步清理。
- 不是所有审计/事务边界都已经完全分离。

---

## 5. 强制第一步搜索

用户明确要求：

> 不管用户给不给论文，第一步都要先搜论文。

已实现：

- `PolicyLoop._forced_initial_search()`
- 如果当前 run 没有成功的 `seek_evidence`，强制生成 `seek_evidence` intent
- queries 来自 `TopicPlanner` 的 `query_directions`
- `max_results=5`
- resolver 给 seek 分配 `300000 microUSD` 预算

同时修复：

- 旧 `needs_resources` 请求已作为“search client configured”关闭
- `query_directions` 自动映射为 `queries`
- `problem_id` 自动映射为 `problem_ids`
- `strategy` 自动补 `{kind, mechanism}`

最新 run 实际执行了：

```text
step 0 seek_evidence done
step 1 seek_evidence done
step 2 seek_evidence audit_revise
step 3 decide
```

但：

```text
scout_hits = 0
```

随后模型选择了：

```text
admit_evidence
```

selector 不是 `staged_document:<sha256>`，resolver 报：

```text
admit_evidence currently requires staged_document:<sha256>
```

所以：

```text
搜索执行了，但没有 hits
没有 evidence
没有 Proposal
```

---

## 6. 当前真实状态

新 workspace：

```text
research_versions: 0
evidence: 0
scout_hits: 0
Review: 0
Method: 0
Proposal: 0
```

预算：

```text
新 workspace：约 1.75 USD 已花 / 18.25 USD 剩余
旧 workspace：约 7.1 USD 已花
```

没有活跃 live run。

---

## 7. 新增文档

```text
docs/handoffs/r5-verification-2026-10-22.md
docs/handoffs/current-problems-todolist-2026-10-22.md
docs/handoffs/project-weekly-2026-10-22.md
```

说明：

- `project-weekly` 是给老师的外部周报草稿，不是内部完整历史。
- 另一个对话应主要读本文和 `current-problems-todolist`，再结合自己的历史写完整周报。
- 不要把 `project-weekly` 当成唯一事实来源。

---

## 8. 当前最重要的问题

### P0-3 搜索返回 0 hits

需要检查：

- 实际 arXiv 查询是否过窄
- ScoutRunner 是否返回 hits
- hits 是否写入 `scout_hits`
- `seek_evidence` 结果绑定是否完整
- 网络/来源是否可用

### P0-4 搜索后动作选择错误

- 0 hits 时应再检索/换查询，而不是直接 admit
- 有 hits 时应使用 `literature_hit:<id>`
- staged upload 必须使用 `staged_document:<sha256>`
- 缺 selector 应触发一次 intent repair，而不是直接 invalid

### P0-1 收尾

- resolver 单元测试
- 所有 action selector
- 旧 exact decision replay
- `invalid_intent` + available selectors

### P0-2 收尾

- 清理旧 audit requirements 路径
- 更新旧测试
- 确保 seek 不再被 audit 机器条件阻塞

---

## 9. 建议另一个对话如何写周报

不要把周报写成“系统已经跑通”。

建议按四维写：

```text
1. 工程运行：R5 补验、ActionIntent、审计分离、测试
2. 自主流程：Topic→Proposal 尚未完成
3. Proposal 设计：尚无 Proposal
4. 经验结论：没有实验，不能声称偏差/MAS 假设成立
```

可以明确写：

```text
本周主要发现：模型不应直接生成数据库事务字段；
已改为 ActionIntent + Resolver；
审计已退出机器前置条件；
但搜索返回 0 hits，admit selector 仍失败；
因此尚无 evidence 和 Proposal。
```

---

## 10. 一句话

> 当前不是“项目完成”，也不是“模型不会科研”；而是 Topic→Proposal 的接口重构已经完成一半，搜索已能执行但 0 hits，admit selector 和 resolver 覆盖仍未收口。请基于本文和你的历史写完整周报，不要把这个中间状态写成成功交付。
