# UI-2 交接：Proposal HITL 决策与审计

> 状态：**UI-2 完成（Proposal 级 HITL）；append-only 审计；不覆盖 Final Review；无认证；P4c/P5 未启动。**
> 日期：2026-10-20
> 代码提交：`f36ee8a`、`b3b4423`
> UI：`http://127.0.0.1:8765`
> 验证：6 个 UI tests；定向 177 passed。

## 1. 做了什么

Proposal 页面新增 Human review：

- `approve_proposal`
- `reject_proposal`
- `request_revision`
- `annotate`

每次操作写 `ui_human_actions`：

```text
action_id
action
target_kind / target_id / target_sha
actor
reason
prev_sha
payload_sha
created_at
```

关键规则：

- append-only，无 update/delete API；
- `prev_sha` 形成可检查的链；
- proposal 决策必须带当前 `target_sha`；
- hash 不匹配返回 409，必须先刷新；
- 人工决定是 **overlay**，不修改 `p3_proposals.status`，不替代 Final Review；
- 不做 claim 级编辑，不直接改 evidence/quote。

## 2. API

```text
GET  /api/runs/{run_id}/actions
POST /api/runs/{run_id}/actions
```

POST body：

```json
{
  "action": "approve_proposal",
  "actor": "reviewer-1",
  "reason": "evidence chain checked",
  "target_kind": "proposal",
  "target_sha": "<current proposal hash>"
}
```

## 3. UI

- Proposal 页显示 latest human decision；
- 显示完整 human audit 表；
- actor/reason 必填；
- 操作后自动刷新；
- 明确写 “does not replace Final Review”。

## 4. 验证

- 6 个 UI tests；
- 定向 **177 passed**；
- 两次 action 后 `prev_sha` 链正确；
- stale hash -> 409；
- `p3_proposals.status` 不变；
- Headless Edge 检查 Human review panel：4 个按钮、reason input，0 console/page error。

## 5. 限制

- 还没有 rubric candidate 的 approve/reject；
- 还没有 pause/resume；
- 还没有多用户/认证/权限；
- 还没有 claim 级编辑；
- 人工决定还不是科学 Gate 的替代品；
- P4c/P5 未启动。

## 6. 后续

- UI-3 Comparison 已完成；
- UI-2b Rubric candidate 审批已完成；
- pause/run control 未做。

## 7. 下一步

- UI-2b：Rubric candidate 审批；
- UI-2c：pause/resume（需要 runner 控制面，不是单纯按钮）；
- UI-3：多 run/topic 对比、人工评审表。
