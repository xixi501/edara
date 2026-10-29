# Kernel / Offer 交接文档

日期：2026-10-23  
仓库：`D:\E-DARA-framework-migration`  
Branch：`codex/framework-migration`  
HEAD：`d63d41c`  
工作树：约 177 个 modified/untracked 文件，**未提交，不能 reset/clean/checkout**。

---

# 1. 一句话交接

当前系统已经从“模型直接输出 exact target/version/head/family/parent”迁移到 **A 方案：Policy Offer + offer_id 选择** 的半成品状态。

已经具备：

```text
PolicyOffer / OfferSelection
offers_from_view
offer_to_decision
PolicyModel.select
PolicyLoop select 分支
assess / review offer 结构已改，但无真实 dispatch/R1 测试
transition / audit prompt 已落地
40 个定向测试通过（仅 4 个测试文件，不是全量）
```

但还不能宣称：

```text
A 已闭环
search → admit → assess → Idea → Method → Proposal 已跑通
有 evidence 或 Proposal
```

下一步必须补真实 `admit_upload → evidence → offers` 集成测试、真实 select→dispatch 测试和离线端到端，才能进入 live。

---

# 2. 用户目标与已确认决策

## 研究主题

```text
低概率事件预测中的偏差
单 agent 与多智能体系统（MAS）的交互是否改变偏差、过度自信与风险配置
```

禁止：

```text
casino
真实赌博
真实交易
真钱操作
```

## 用户已确认

```text
不预设偏差必然存在、必然高估，或 MAS 必然放大问题
区分事件概率、模型自信、概率校准、风险配置行为
不把低概率 token / 罕见模型输出 / 罕见模型故障直接等同于外部事件预测偏差
风险配置偏离必须相对明确损失、成本、预算、决策基准
文献结果、假说、系统观察分别表述
```

## 方案决策

```text
A：升级现有 research_observation.legal_actions 为 concrete offers
不新建完整 Kernel
旧 archive Kernel 只作设计参考
```

## 预算

```text
每个 workspace 的 limit_microusd 都是 20,000,000，即 20 USD
这不是全局累计上限
当前累计 settled 约 10.1 USD，未超过 20 USD
新 clean workspace 可单独获得 20 USD limit
但当前不应直接跑 20 USD live
建议先离线闭环，再 5 USD 小 live
```

## 交付规则

`AGENTS.md` 已规定：

```text
输出计划前，必须独立子 agent 对抗性审查
交付工作前，必须独立子 agent 审查
无法采纳的审查意见必须说明
```

---

# 3. 重要历史与设计背景

## 3.1 旧 Kernel

归档是 git tag/commit，不是工作树目录：

```text
archive/pre-legacy-retirement-20261020
```

读取方式：

```powershell
git show archive/pre-legacy-retirement-20261020:src/edara/framework/domain/dispatch.py
git show archive/pre-legacy-retirement-20261020:src/edara/framework/domain/policy_output.py
```

旧 Kernel 实际只提供：

```text
dispatch / cancel / stop / wait
role + targets 的子集
```

它**没有**：

```text
offer_id
target_version
expected_head
family_id
parent_versions
```

所以：

> 不能声称“复用旧 concrete offer 实现”。当前 A 方案是借鉴旧 Kernel 的“先授权合法动作，再由 Policy 选择”原则，新写 concrete Offer。

## 3.2 旧系统实际失败模式

之前 live 反复出现：

```text
target_version 不是当前 head
family_id = artifact_id
parent_versions 不是合法链
required_by = 'idea_authored'
inspect selector 不合法
staged document 不在 inspect 支持范围
audit 反复拒绝 search
```

根因：

```text
模型被迫生成数据库事务字段
resolver 再猜 exact 状态
audit 生成机器前置条件
```

A 方案就是为了消除这三层。

---

# 4. 当前代码状态

## 4.1 新增

### `src/edara/framework/policy/offers.py`

核心类型：

```python
class PolicyOffer(Contract):
    offer_id
    action
    artifact_kind
    target_version
    expected_head
    family_id
    parent_versions
    problem_ids
    evidence_refs
    parameters
    budget_microusd
    transition
    contract_version
    mandate_version
    observation_id
    expected_selection_revision
    summary
    observation_revision

class OfferSelection(Contract):
    offer_id
    reason
```

核心函数：

```python
offers_from_view(view) -> list[PolicyOffer]
offer_to_decision(offer) -> PolicyDecision
```

当前生成的 offers：

```text
seek_evidence
inspect
admit_evidence
assess_evidence
author_artifact（idea/method/proposal）
review_version
select_candidate
```

当前 cap：

```text
总 offer 最多 30
```

### `PolicyModel.select`

`src/edara/framework/policy/model.py`

模型只输出：

```json
{"offer_id":"offer-...","reason":"..."}
```

没有 provider 级 dynamic JSON Schema；只靠：

```text
prompt 中列出 offers
OfferSelection extra=forbid
loop 中校验 offer_id 必须属于当前 offers
```

## 4.2 修改

### `src/edara/framework/policy/loop.py`

`_choose()` 当前逻辑：

```text
if saved decision:
    research_protocol 且没有 offer_json → stale_decision
    else return saved

if PolicyModel has select:
    offers = offers_from_view(observation)
    if not offers → no_legal_offers
    selection = PolicyModel.select(...)
    chosen = offers 中匹配 offer_id
    if 不存在 → invalid_offer
    持久化 offer_json
    decision = offer_to_decision(chosen)
elif research_protocol:
    raise offer_selection_required
else:
    旧 decide/ActionIntent/resolver
```

注意：

```text
旧 fallback 仍然存在，但仅在对象没有 select 且不是 research_protocol 时可达。
research_protocol 下已禁止无 select 的旧路径。
```

### `src/edara/framework/policy/models.py`

`PolicyDecision` 新增：

```text
transition: str | None
```

### `src/edara/framework/policy/research_observation.py`

新增：

```text
search_queries
```

来源：

```text
topic_briefs.content_json.query_directions
```

注意：

```text
当前只是 flatten 后的 query 列表，不是按 direction 结构化。
offers_from_view 首搜取前 6 个，第二轮取 [6:12]，可能仍偏向靠前的 direction。
```

### `src/edara/framework/policy/db.py`

`policy_steps` 新增列：

```text
offer_json
```

旧 `intent_json` / `decision_json` 保留。

### `src/edara/framework/policy/requirements.py`

已删除：

```text
audit.required_changes -> Requirement
```

当前 `requirements.py` 仍会读取：

```text
audit.output_requirements
audit.carried_limits
decision.transition
```

但新 `AUDIT_SYSTEM` 不再产生 `output_requirements` / `carried_limits`，`normalise_audit_decision` 也会清空它们，所以新路径实际只依赖：

```text
decision.transition
```

重要限制：

```text
“旧 receipt 兼容”只适用于已经归一化为 advisory-only 的 audit。
含旧 output_requirements / carried_limits / prerequisites /
progress_assessments 的历史 audit，不能保证通过
requirements._source 的 normalize 后相等比较；
可能需要迁移，或明确不支持这类旧 receipt 的新 Requirement 记录。
```

当前没有旧 receipt 回放测试。不要声称旧 machine-field audit 完全兼容。

不要期望新 audit 生成 machine requirements。

如果 `decision.transition` 不在 `TRANSITIONS.values()`：

```text
audit_requirement_target_invalid
```

### `src/edara/framework/policy/dispatch.py`

`set_execution_context` 优先读：

```text
decision.transition
```

已删除：

```text
seek_evidence / admit_evidence / assess_evidence / review_version / inspect
→ idea_to_method
```

的 action fallback。

但 `dispatch.py:75` 仍保留：

```python
required_by = transition or "idea_to_method"
```

以及 role / supplement / p3 fallback。文档不能声称所有 fallback 已删。

### `src/edara/framework/policy/model.py`

`AUDIT_SYSTEM` 已改为只要求：

```text
verdict
risk
reason
required_changes
```

明确不要：

```text
prerequisites
output_requirements
carried_limits
progress_assessments
```

## 4.3 旧 ActionIntent / Resolver

仍然存在：

```text
src/edara/framework/policy/intent.py
src/edara/framework/policy/resolver.py
```

用途：

```text
历史 replay / 非 research_protocol 的旧路径
```

新 research protocol 不走。

---

# 5. 当前 Offers 的真实行为

## 5.1 初始状态

如果：

```text
没有 literature_hits
budget > 0
allowed seek_evidence
```

只返回一个 batch seek offer：

```text
queries = search_queries[:6]
problem_ids = 当前 problems
budget = 300000
```

并 **提前 return**，不会再给 inspect/staged/author。

这保证第一步先搜索。

## 5.2 搜索后

### hits 有 relevant/candidate/eligible

生成：

```text
admit_evidence(hit_id)
inspect(hit_id)
```

### hits 全部 rejected

生成第二轮搜索：

```text
queries = search_queries[6:12] 或前 6 个
round=2
```

但：

```text
当 query 少于 12 个时会重复第一轮
```

### staged documents

为每个 staged document 生成：

```text
inspect(document_sha256)
admit_evidence(source="uploads", document_sha256=...)
```

## 5.3 idea / method / proposal

```text
没有 idea → author first idea
有 idea → 优先 selected_id，否则 ideas[0] 作为 current
method → parent = selected idea，否则 ideas[0]
proposal → parent = selected method，否则 methods[0]
```

注意：

```text
artifacts 来自 research_heads，所以不是旧版本
但“第一个 head”不等于 current selection，这是策略问题，不是 stale
```

## 5.4 assess / review

```text
evidence 存在 → assess_evidence:
  evidence_refs = 前 20 个 evidence
  problem_ids = 当前 problems
```

method/proposal review：

```text
reviewable = method/proposal
  且没有 eligibility.review_complete
  且没有 eligibility.review_bundle_id
```

注意：

```text
review_complete 字段实际不存在；主要靠 review_bundle_id 过滤。
```

## 5.5 select

只对：

```text
qualification == eligible
且 version_id != current selected
```

生成 select offer。

---

# 6. 尚未解决的关键问题

## P0-1：真实 staged upload 去重仍无效

当前尝试：

```text
evidence[*].payload.document_sha256
document.paper_id
```

但真实 p1a evidence payload 在 `src/edara/framework/p1a/agents.py:133-138` 只写：

```text
mechanism / conditions / effect / limitations
dataset / metric / baseline / result
```

不包含 `document_sha256`。同时 staged document 的 `paper_id` 实测为 `None`。

因此：

```text
admitted staged document 仍会重复生成 admit offer
```

新增测试：

```text
test_admitted_staged_document_is_not_offered_again
```

使用合成 payload：

```json
{"document_sha256":"sha-1"}
```

**没有走真实 `admit_upload → evidence → offers`**，不能证明真实去重。

### 需要

```text
真实上传准入后，建立 upload → evidence 的稳定关联
可选键：
  upload paper_id
  document_sha256
  source record id
```

## P0-2：review_bundle_id 过滤已生效，但语义不完整

`review_bundle_id` 是实际存在的字段，当前 `reviewable` 会排除带该字段的 method/proposal。

但：

```text
review_bundle_id 不必然表示 review 已完成。
pending / failed / unavailable 的 review 也可能已有 bundle_id。
```

当前实现会排除所有带 bundle 的 method/proposal，却没有提供：

```text
recover_review
或
按 bundle status 区分 review offer
```

因此可能把 pending/failed review 变成不可恢复。

需要补：

```text
真实 review → method/proposal → offers 测试
按 bundle status 决定 review / recover
```

在补测试前，不要宣称 review 状态处理完整。

## P0-3：select 分支没有真实 dispatch 测试

目前只有：

```text
offers 生成字段断言
```

没有：

```text
PolicyModel.select 返回合法 offer
→ PolicyLoop
→ validator
→ Dispatcher
→ 实际动作
```

## P0-4：assess / method review 没有实际执行测试

`assess_evidence` 的 `problem_ids` 结构已补，`review_version` 已去掉 eligible 前置，但都没有实际 dispatch/R1 测试。

## P0-5：saved decision 仍可绕过当前 offers

`loop.py` 中：

```text
saved decision 有 offer_json → 直接返回
```

不会重新校验 offer 是否仍属于当前 offers。

这是历史 replay 语义；若用于新 research protocol，需要显式区分：

```text
legacy replay
vs
current decision
```

## P0-6：search_queries 不是按 direction 结构化

`research_observation.search_queries` 是 flatten 列表。

`offers_from_view` 取前 6 个，不能保证每个 direction 一条。

之前 TopicPlanner 已生成 6 个 directions，但首搜可能仍偏向第一方向。

## P0-7：测试覆盖不足

当前：

```text
40 passed
```

仅覆盖 4 个文件：

```text
test_policy_offers.py
test_policy_loop.py
test_policy_requirements.py
test_policy_actions.py
```

不是全量。

`test_policy_offers.py` 只有 7 个测试，其中 assess/review 只断言字段，没有实际执行。

不存在真实：

```text
select → dispatch
admit_upload → evidence → offers
R1 review → offer
```

集成测试。

---

# 7. 当前 workspace 与预算

| workspace | versions | evidence | hits | settled | available | 状态 |
|---|---:|---:|---:|---:|---:|---|
| `topic-to-proposal-20261022` | 2 | 0 | 0 | 7,116,643 | 12,783,643 | 旧主 workspace，只读保留 |
| `...-rq1-rq3` | 0 | 0 | 0 | 1,342 | 19,998,658 | 启动审计失败，未使用 |
| `...-rq1-rq4` | 0 | 0 | 0 | 1,745,799 | 18,254,201 | 早期 rq1-4，已污染 |
| `...-rq1-rq4-clean` | 0 | 0 | 19 | 1,023,661 | 18,976,339 | 有 19 rejected hits |
| `...-rq1-rq4-q2` | 0 | 0 | 26 | 256,263 | 19,743,737 | 最新 query workspace |

单位：microUSD。

重要：

```text
旧 workspace 有 unknown hold ≈ 99,714 microUSD
不要重试 unknown operation
不要 reset / clean / checkout
每个 workspace 的 20M 是独立 limit，不是全局累计 20 USD
当前累计 settled 约 10.1 USD
```

---

# 8. 当前已知运行事实

## 8.1 搜索

搜索执行本身曾经成功：

```text
clean workspace: 19 hits
q2 workspace: 26 hits
```

但：

```text
全部 rejected 或未准入
evidence = 0
```

q2 的 query directions 已包含：

```text
LLM calibration
multi-agent debate
single agent vs multi-agent
risk allocation
```

## 8.2 Inspect

已修：

```text
selector 前缀 staged_document:<sha>
literature_hit:<id>
evidence:<id>
rq:<id>
problem:<id>
```

`_inspect` 支持：

```text
version
evidence
problem/family/request
scout_hit
staged_document
job/section/paper/review_bundle
```

但最新 `offers_from_view` 的 inspect offer 仍可能生成，实际 `_inspect` 是否支持所有 offer identity，需要用真实 dispatch 验证。

## 8.3 Audit

已去掉：

```text
audit.required_changes -> Requirement
```

`AUDIT_SYSTEM` 已改成 advisory-only。

但仍需验证：

```text
旧 audit receipt 兼容
live audit 是否还会因为无 output requirement 拒绝
```

## 8.4 Proposal

没有 Proposal。

```text
evidence = 0
Idea = 0（新 workspace）
Method = 0
Proposal = 0
```

---

# 9. 下一步建议（按顺序）

## Step 1：补真实 upload 去重

必须用真实：

```text
admit_upload
→ evidence
→ offers_from_view
```

验证，而不是合成 payload。

先确认：

```text
staged_documents 中哪个字段能关联 evidence
```

候选：

```text
paper_id
document_sha256
source record id
```

如果不存在，需要在 `admit_upload` 写入 evidence 时保存 `document_sha256` 或 upload id。

## Step 2：补 select → dispatch 测试

测试：

```text
PolicyModel.select 返回合法 offer_id
→ PolicyLoop
→ validator
→ Dispatcher
→ 实际 seek/admit
```

还要测：

```text
offer_id 不在当前 offers → invalid_offer
无 offers → no_legal_offers
raw output 带 target_version → OfferSelection 拒绝
```

## Step 3：补 assess / method review 真实测试

```text
admit evidence
→ assess_evidence
→ evidence_assessments
→ Idea
→ review
→ select
→ Method
→ review
→ Proposal
```

## Step 4：补离线端到端

使用 fake clients / fixed fixture：

```text
topic contract
→ seek_evidence
→ admit_evidence
→ assess_evidence
→ author idea
→ review
→ select
→ author method
→ review
→ author proposal
```

断言：

```text
所有 exact IDs 来自 Offer
没有模型生成 target/head/family/parent
R1 三评/资格
selection
Proposal Gate
```

## Step 5：只有离线全绿后 live

建议：

```text
新 clean workspace
5 USD 首次 live
```

不要直接 20 USD。

验收：

```text
search 实际执行
hits relevance > 0
admit 成功
assess 成功
Idea 产生
Review 产生
```

失败即停，不重试 unknown。

---

# 10. 不要做的事

```text
不要 reset / clean / checkout
不要覆盖未提交改动
不要重试 unknown operation
不要用 live 做 schema 发现
不要手工补 Proposal
不要为了通过降低 R1 Gate
不要把 40 passed 当成全量验证
不要宣称 A 已闭环
```

---

# 11. 关键命令

## 定向测试

```powershell
.venv/Scripts/python.exe -B tools/test_runner.py run -- `
  tests/framework/test_policy_offers.py `
  tests/framework/test_policy_loop.py `
  tests/framework/test_policy_requirements.py `
  tests/framework/test_policy_actions.py -q
```

期望：

```text
40 passed
```

如果 HEAD / 工作树变化，40 passed 不能直接复用。

## 检查 q2 offers

```powershell
$env:PYTHONPATH='D:\E-DARA-framework-migration\src'
@'
from edara.framework.p1a.db import Database
from edara.framework.policy.research_observation import snapshot
from edara.framework.policy.offers import offers_from_view
p=r'D:\E-DARA-framework-data\verification\topic-to-proposal-20261022-rq1-rq4-q2\研究低概率事件预测中的偏差-以及单-agent-与多智能体系统-mas-的交互是-b2cacf58\research.db'
db=Database(p)
v=snapshot(db.conn,budget_microusd=20000000)
print([(o.action,o.parameters,o.target_version) for o in offers_from_view(v)])
'@ | .venv/Scripts/python.exe -X utf8 -B -
```

## 检查 git

```powershell
git status --short
git rev-parse --short HEAD
```

期望 HEAD：

```text
d63d41c
```

---

# 12. 交接检查清单

新接手模型应先确认：

```text
[ ] 当前 branch / HEAD 没变
[ ] 工作树未 reset
[ ] 40 passed 可复现
[ ] q2 offers 能生成
[ ] offer_to_decision 有 contract/mandate/observation
[ ] 已确认 staged 去重当前无效：
    paper_id = None
    evidence.payload 无 document_sha256
    不能把这条当“待验证”
[ ] 没有未经授权 live
```

完成以上，再进入 Step 1。

---

# 13. 关键文件索引

```text
src/edara/framework/policy/offers.py
src/edara/framework/policy/model.py
src/edara/framework/policy/loop.py
src/edara/framework/policy/models.py
src/edara/framework/policy/research_observation.py
src/edara/framework/policy/db.py
src/edara/framework/policy/requirements.py
src/edara/framework/policy/dispatch.py
src/edara/framework/policy/intent.py
src/edara/framework/policy/resolver.py
tests/framework/test_policy_offers.py
tests/framework/test_policy_loop.py
tests/framework/test_policy_requirements.py
tests/framework/test_policy_actions.py
AGENTS.md
```

归档参考（用 git show，不在工作树路径下）：

```powershell
git show archive/pre-legacy-retirement-20261020:src/edara/framework/domain/dispatch.py
git show archive/pre-legacy-retirement-20261020:src/edara/framework/domain/policy_output.py
```

---

# 14. 交接结论

当前不是“完成”，而是：

```text
Offer 授权层已存在
select 路径已接入
关键绑定和审计路径已修
40 个定向测试通过
但真实 upload 去重、select dispatch、assess/review 执行、离线端到端仍未完成
```

下一步必须用真实集成测试证明：

```text
Offer → select → dispatch → evidence → assess → Idea → Review → Method → Proposal
```

在这条链通过之前，不启动 live。
