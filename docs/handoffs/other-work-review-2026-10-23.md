# 除 Kernel / Offer 外，目前还需要检查的工作

日期：2026-10-23  
仓库：`D:\E-DARA-framework-migration`  
用途：交给下一位模型检查，不替代 `kernel-a-handoff-2026-10-23.md`。

下面按风险排序。不是全部都是 bug，但都是会影响新模型判断的地方。

---

# P0：可能直接导致错误结论或流程不可恢复

## 1. 工作树是 177 个未提交改动，R1–R5 全部混在一起

事实：

```text
branch: codex/framework-migration
HEAD: d63d41c
modified/untracked: 177
git_committed: false
git_pushed: false
```

风险：

```text
无法区分哪些是 R1-R5 已完成工作
哪些是这两天为 Topic→Proposal 临时修复
哪些是用户文件
```

要检查：

```text
git status --short
git diff --stat
```

不要 reset / clean / checkout。

---

## 2. Feature Registry 校验失败，但能力清单仍保留通过数字

事实：

```text
evaluation/manifests/current-capabilities-v1.json
registry_global_validation.passed = false
error: features[167].implementation fields differ:
       missing=[] unknown=['maintenance']
```

同时该文件里有：

```text
582 passed
637 passed
git_committed: false
```

风险：

```text
能力清单不是当前工作树的完整有效记录
637 passed 不能直接当成 R5 最终验收
```

要检查：

```powershell
python tools/feature_registry.py validate --repo .
```

不要用旧的 637/582 数字覆盖当前事实。

---

## 3. R5 文档自身说“partial”，但全量数字容易被误读

`docs/handoffs/r5-verification-2026-10-22.md` 明确：

```text
R5 仍为 partial_implementation_not_finally_accepted
637 passed 只是当前工作树的定向/全量证据
真实 Docker、live、真实课题仍未成立
```

但同文件又写：

```text
全量框架 637 passed / 1 skipped
```

风险：

```text
新模型可能把 637 当成 R5 已完成
把“测试通过”当成“实验能力已验收”
```

要检查：

```text
R5 是否仍冻结
是否允许修改 R5 生产代码
```

---

## 4. A 方案存在“两套 legal actions”并行

现在同时有：

```text
research_observation.legal_actions
  → 只有 action 名和部分 preconditions

offers_from_view
  → concrete offers
```

风险：

```text
两者可能不一致
Policy 看到的 legal_actions 和 offers 不是同一套授权
未来修一个，另一个仍旧
```

这正是 A 方案想避免的“第二状态源”，目前只完成一半。

要检查：

```text
legal_actions 是否应从 offers 派生
还是删除旧 legal_actions 名称列表
```

---

## 5. 无 offers 时是硬失败，不是可恢复状态

当前 `loop.py`：

```text
PolicyModel 有 select
offers 为空
→ no_legal_offers
```

没有：

```text
request_user_input
conclude
paused_budget
needs_resources
```

风险：

```text
预算耗尽、source 未配置、无合法动作时
系统直接 dispatch_failed
不能给用户一个可处理状态
```

要检查：

```text
Kernel/Offer 是否必须提供 request/conclude offer
或 loop 是否要转成 status=needs_user_decision
```

---

## 6. author method/proposal 可能从 unqualified parent 生成

`offers_from_view` 目前：

```text
parent = selected/current idea
if parent and not methods:
    offer method
```

没有检查：

```text
parent eligibility == eligible
```

Proposal 同样没有检查 method 是否 eligible。

风险：

```text
Offer 生成成功
validator 拒绝
流程回到 invalid_decision
```

要检查：

```text
method/proposal offer 是否只从 eligible parent 生成
还是允许 draft parent，由 validator/R1 决定
```

---

## 7. staged 去重仍然无效（Kernel 交接文档已写）

事实：

```text
staged document.paper_id = None
p1a evidence payload 不含 document_sha256
```

当前代码虽然加了：

```text
admitted_papers
admitted_hashes
```

但真实 upload 不会命中。

风险：

```text
已准入的 staged document 会重复 offer admit
重复消耗
重复 evidence
```

要检查：

```text
admit_upload → evidence 的关联键
是否需要写 upload_id / sha256 到 evidence
```

---

## 8. review_bundle_id 过滤会排除 pending/failed review

当前：

```text
reviewable = method/proposal
  无 review_complete
  无 review_bundle_id
```

但：

```text
pending / failed / unavailable review 也可能有 bundle_id
```

风险：

```text
新 method/proposal 永远拿不到 review offer
或已失败 review 无法恢复
```

要检查：

```text
bundle status
是否需要 recover_review offer
是否应按 status 而不是 bundle_id 存在性过滤
```

---

## 9. 搜索 query 仍然不是按 direction 均衡

`research_observation.search_queries` 是 flatten 列表。

`offers_from_view`：

```text
首搜取前 6 个
第二轮取 [6:12]
```

风险：

```text
如果第一个 direction 有 3 个 query
前 6 个可能仍然偏向第一个方向
第二轮在 query 少于 12 个时重复第一轮
```

要检查：

```text
是否应按 direction 取第一个/第二个 query
是否记录 search round
```

---

## 10. 所有 hits rejected 时，没有真正的查询重构

当前只有：

```text
第二轮固定 query
```

没有：

```text
根据 rejected titles/abstract 重新生成 query
coverage judge 反馈
最大轮数后的 request/conclude
```

风险：

```text
26 hits 全部 rejected
→ 只换固定 query
→ 仍然 rejected
→ 回到 staged documents
```

要检查：

```text
coverage/relevance 反馈是否应进入 query refinement
```

---

## 11. saved decision 有 offer_json 时不再校验当前 offers

`loop.py`：

```text
saved decision + offer_json → 直接返回
```

风险：

```text
resume 时 offer 已过期
仍执行旧 decision
```

要检查：

```text
是否要重新计算 offers
offer_id 是否仍在当前 offers
不是则 stale_decision
```

---

## 12. dispatch 仍有 required_by 兜底

`dispatch.py` 已删 action fallback，但仍有：

```python
required_by = transition or "idea_to_method"
```

风险：

```text
非 artifact 动作仍可能生成 idea_to_method requirement
```

要检查：

```text
没有 transition 时是否应拒绝
而不是默认 idea_to_method
```

---

## 13. requirements 的旧 audit 兼容没有回放测试

`normalise_audit_decision` 会清空：

```text
output_requirements
carried_limits
prerequisites
progress_assessments
```

但 `requirements._source` 会比较：

```text
audit_job.result
step.audit_json
```

旧 audit 含 machine fields 时：

```text
normalize 后不相等
→ audit_requirement_not_approved
```

风险：

```text
旧 receipt 不能可靠 replay
```

要检查：

```text
旧 audit 是否需要迁移
还是明确只支持 advisory-only 新 audit
```

---

# P1：设计/可维护性问题

## 14. `PolicyDecision.transition` 是新增字段，但没有登记

已加：

```text
PolicyDecision.transition
```

但需要检查：

```text
Feature Registry
docs/ARCHITECTURE
schema 文档
旧 decision replay
```

风险：

```text
新字段只在代码里，文档和 registry 不知道
```

---

## 15. `_forced_initial_search` 仍然存在

新路径已由 offers 生成 seek。

但旧：

```text
_forced_initial_search
```

还在 loop 中。

风险：

```text
两条首搜路径
legacy 和新路径行为不同
```

要检查：

```text
是否删除
或明确仅 legacy
```

---

## 16. offer cap 只有总上限 30，没有分类 cap

当前：

```text
总 offer ≤ 30
```

但没有：

```text
inspect 最多几个
admit 最多几个
review 最多几个
```

风险：

```text
19/26 hits 的 inspect 可能挤掉 author/review
```

要检查：

```text
每类 cap
排序：current/eligible/relevance
```

---

## 17. inspect 仍会给 rejected hits

当前只要 hit 在 `literature_hits` 里就给 inspect offer。

但 26 条全是 rejected。

风险：

```text
模型可能反复 inspect 不相关 hit
浪费步骤和上下文
```

要检查：

```text
是否只 inspect top-N relevant
rejected hit 是否应完全不可 inspect
```

---

## 18. method/proposal 只有“首次 author” offer

当前：

```text
if parent and not methods: offer method
if parent and not proposals: offer proposal
```

风险：

```text
review 要求修改后
没有 revise method/proposal offer
流程可能停在 R1
```

要检查：

```text
是否需要 current method/proposal revision offers
```

---

## 19. `PolicyModel.select` 没有 provider 级 schema

当前只有：

```text
prompt 列出 offers
本地 OfferSelection extra=forbid
loop 校验 offer_id
```

没有测试：

```text
raw 输出带 target_version
raw 输出带额外字段
raw 输出不在 offers
```

风险：

```text
模型仍可能生成事务字段，只是被本地拒绝
```

---

## 20. 测试数字容易被误读

当前：

```text
40 passed
```

只是：

```text
test_policy_offers.py
test_policy_loop.py
test_policy_requirements.py
test_policy_actions.py
```

不是全量。

没有：

```text
select → dispatch
admit_upload → evidence → offers
R1 review → offer
assess 实际执行
```

---

# P2：文档、预算、历史记录问题

## 21. `current-problems-todolist-2026-10-22.md` 已过时

它还在描述：

```text
ActionIntent / resolver
required_by
P0-1...
```

这些已经被 A 方案部分取代。

风险：

```text
新模型按旧 todo 继续修 resolver
```

---

## 22. `topic-to-proposal-live-plan-2026-10-22.md` 已过时

它描述的是旧 live 路径，不是当前 offers/select。

要检查：

```text
是否标记 superseded
```

---

## 23. 旧 R5 交接与当前工作树不一致

`r1-r5-2026-10-22.md`、`r5-verification-2026-10-22.md` 是 10-22 的状态。

当前工作树已经又改了 177 个文件。

风险：

```text
把旧 637 passed 当成当前状态
```

---

## 24. 预算碎片化

当前有 5 个 workspace：

```text
topic-to-proposal-20261022
rq1-rq3
rq1-rq4
rq1-rq4-clean
rq1-rq4-q2
```

累计 settled 约：

```text
10.1 USD
```

旧主 workspace 还有：

```text
unknown hold ≈ 99,714 microUSD
```

风险：

```text
新模型重复开 workspace
重复授权 20M
unknown 被重试
```

要检查：

```text
哪个 workspace 是唯一 continuation
其他是否只读
```

---

## 25. `docs/GROUP-MEETING-2026-10-19.md` 是用户修改

`git status` 显示 modified。

风险：

```text
不要覆盖
不要把它当普通文档改
```

---

## 26. `pyproject.toml` 等构建文件也被修改

风险：

```text
依赖/打包变化未验证
不要直接 wheel/install 当成当前能力
```

要检查：

```text
git diff pyproject.toml
是否与本次研究流程无关
```

---

# 建议新模型优先检查的顺序

```text
1. Feature Registry 为什么 false
2. 177 个未提交改动的来源
3. R5 是否仍 partial
4. legal_actions 与 offers 两套授权
5. staged 去重、review_bundle_id、no_legal_offers
6. 40 passed 的覆盖范围
7. 旧 todo/live plan 是否标记 superseded
```

一句话：

> 除了 Kernel/Offer，当前最大的风险不是某个 bug，而是 **工作树、能力清单、R5 状态、旧文档和两套 legal actions 已经不一致**；新模型如果直接相信旧数字或旧 todo，会走错方向。
