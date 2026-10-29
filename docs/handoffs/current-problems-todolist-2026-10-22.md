# 当前问题 Todo List（2026-10-22）

> 用途：把 Topic→Proposal 真实运行中暴露的问题按轻重缓急整理成可讨论、可验收的清单。
> 本文只定义问题、原因、修复方向和验收标准，不代表已经完成。

## 当前事实

```text
TopicContract：已建立
RQ：6 个
种子论文：3 篇已暂存
research_versions：2（Idea）
evidence：0
scout_hits：0
Review/Method/Proposal：无
已结算：约 7.5 USD
unknown hold：约 0.10 USD
剩余：约 12.5 USD
```

已经越过的失败：

```text
AuditDecision 字段形状
request_user_input version 绑定
audit receipt 与 normalized audit 不一致
stale target
family_id = artifact_id
Idea parent_versions 链
```

最近失败：

```text
author_artifact 上下文/输出预留超限
```

---

# P0：不解决就无法形成闭环

## [ ] P0-1 引入 ActionIntent + 确定性 resolver

### 现象

模型被迫输出：

```text
target_version
expected_head
family_id
parent_versions
required_by
prerequisites
```

然后反复报：

```text
target_version 不是当前 head
family_id 不是真实 family
parent_versions 不是合法链
required_by 不是合法 transition
prerequisites 不是精确 ID
```

### 原因

这些是数据库内部状态，不是科研判断。

模型只看到有损 observation，无法可靠知道当前 head、family、parent。

### 修复方向

模型只输出语义意图：

```text
revise_current_idea
admit_staged_document(hash)
search_for_problem(problem_id)
review_exact_version(version_id)
```

由系统 resolver 解析成：

```text
target_version
expected_head
family_id
parent_versions
```

### 验收

- 模型输出中不再要求 target/head/family/parent。
- 同一语义意图在不同当前 head 下都能正确解析。
- 解析结果写入 report，可审计。
- 不改变科学 payload。

### 依赖

无。P0 最高优先级。

---

## [ ] P0-2 审计与事务分离

### 现象

LLM audit 输出：

```text
condition: eligible
reference: "rv-0ae72... is the active head"
```

系统把它当精确数据库条件，导致：

```text
audit_revise
→ seek_evidence 不 dispatch
→ 无搜索
```

### 原因

把 LLM 自然语言判断当成机器硬前置条件，是范畴错误。

### 修复方向

```text
LLM audit：verdict + scientific concerns + required_changes
系统：根据 action 类型和当前状态生成确定性 preconditions
```

审计不再生成：

```text
required_by
progress_assessments
精确 operation receipt
```

### 验收

- audit 只影响科学判断和修订建议。
- 技术前置条件由系统生成。
- seek_evidence 不再因为审计文本 ID 失败。
- 审计结果仍可追溯。

### 依赖

P0-1 的 action 类型。

---

## [ ] P0-3 真实模型输出的离线回放

### 现象

每修一个 schema，就在 live run 发现下一个错误；已花约 7.5 USD，仍无 evidence。

### 原因

现有测试主要使用 fake client / 合规 fixture，没有覆盖真实模型的：

```text
额外字段
字符串/对象混用
中文枚举
自然语言 ID
超长输出
重复请求
```

### 修复方向

从当前 workspace 的 `calls` / `policy_steps` 提取真实失败样本，脱敏后：

```text
tests/fixtures/model_outputs/
```

增加回放：

```text
raw model output
→ normalizer
→ validator
→ action resolver
→ assert expected failure/success
```

不调用模型，不花预算。

### 验收

- 已知失败形状全部离线覆盖。
- 离线回放通过前不启动 live。
- 每个失败都有明确 failure_class。

### 依赖

P0-1、P0-2 的接口。

---

## [ ] P0-4 Author 请求上下文/输出预留超限

### 现象

```text
Complete actual request and output allocation exceed the verified context;
split the task without dropping mandatory material
```

### 原因

author packet 同时包含：

```text
topic
全部 requirements
evidence
prior versions
schema
```

6 个 RQ + 完整状态导致超限。

### 修复方向

```text
1. 分段 author：
   - requirement summary
   - current stage upstream
   - evidence subset
2. 降低该角色 max output 预留
3. 仍超限则拆成 author 子任务
```

不能截断 mandatory evidence/requirements。

### 验收

- author 不再因上下文失败。
- 必需 evidence/requirement 不丢失。
- 生成版本仍绑定 exact operation。

### 依赖

P0-2、P0-1。

---

# P1：影响闭环质量与效率

## [ ] P1-1 缩小第一个垂直切片

当前一次 run 做：

```text
6 个 RQ
3 篇种子
自主检索
多候选
Idea/Method/Proposal
三人 Review
```

### 原因

没有先验证最小闭环。

### 修复方向

先做：

```text
1–2 个 RQ
3 篇种子
search
admit
1 个 Idea
1 个 Method
1 个 Proposal
```

通过后再扩。

### 验收

- 最小链在离线回放通过。
- live 只验证这一条链。
- 不宣称全 RQ 覆盖。

---

## [ ] P1-2 分离失败状态

当前所有失败都表现为：

```text
dispatch_failed
invalid_decision
audit_failed
```

### 修复方向

至少区分：

```text
scientific_rejected
technical_blocked
schema_unrecoverable
resource_exhausted
needs_user_decision
stale_inputs
```

### 验收

- 终态能直接说明阻塞层。
- 不把工程失败写成科学拒绝。
- 不把 schema 失败写成 invalid science。

---

## [ ] P1-3 用户请求作为真正停止边界

### 已完成

- `request_user_input` 清空 version 绑定。
- 不进入 audit。
- 有 pending request 时停止。

### 仍需验证

- 回答后持久化为决策记录。
- 不重复生成同一请求。
- 决策记录能进入 exact artifact version。

### 验收

- 一次问题只生成一个有效 request。
- 回答后下一 run 读取记录，不重复问。
- 不出现三个重复请求。

---

## [ ] P1-4 统一 operation receipt 与归一化结果

### 已完成

`requirements.py` 现在比较：

```text
raw receipt
→ normalise_audit_decision
→ AuditDecision
```

### 仍需

- 对 author 的 format repair 也做同样收口。
- 明确 raw / normalized 双存策略。
- 不把“归一化差异”当成 receipt 伪造。

---

# P2：工程收尾和可观测性

## [ ] P2-1 失败分类与可观测性

每次失败输出：

```text
failure_class
blocking_layer
exact_ids
recoverable_by
```

避免手工查 policy_steps/jobs/calls。

## [ ] P2-2 收紧通用 adapter

当前偏宽：

```text
required_by 默认 idea_to_method
family_id artifact→family 映射
prerequisites 降级 advisory
```

修复方向：

- 每次归一化写 report。
- 不能静默改语义。
- 默认值必须在测试中明确断言。

## [ ] P2-3 R5 继续冻结

- 不改 R5 生产代码。
- 不把 R5 未提交工作混入本次修复。
- R5 仍为 partial。

---

# 建议执行顺序

```text
1. P0-1 ActionIntent resolver
2. P0-2 审计/事务分离
3. P0-3 离线回放真实失败样本
4. P0-4 author 上下文
5. P1-1 最小垂直切片
6. 再启动 live
7. P1-2/P1-3/P2 收口
```

## 停止线

在 P0-1 到 P0-4 完成前：

```text
不再启动新的 live run
不再用 live 发现 schema
不再手工补 Proposal
不重置当前 workspace
不重发 unknown
```

---

# 讨论问题

1. ActionIntent 是否只保留：
   ```text
   action
   semantic_target
   reason
   expected_information
   ```
   还是需要保留少量显式 version 选择？

2. 审计是否完全退出机器前置条件，只保留：
   ```text
   verdict
   scientific concerns
   required_changes
   ```
   ？

3. 是否接受先缩小到 1–2 个 RQ 的最小 Proposal 链？

4. 是否接受在当前 workspace 用剩余预算继续，还是新建干净 workspace 并单独授权预算？
