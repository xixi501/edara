# Policy Commander v1 交接

> 状态：**live 验证通过：v4 stop；shadow stale-P3 实际 dispatch p3 → p4b → stop。**
> v4 未生成 v5，未修改 Proposal。
> 代码：`src/edara/framework/policy/`
> 测试：`tests/framework/test_policy_loop.py`

## 1. 它是什么

```text
Observation
→ DeepSeek Policy decision
→ deterministic validation
→ GLM high-risk audit
→ role-level dispatch
→ ledger
→ re-observe
```

不是规则 if/else；`edara-policy plan` 仍保留为只读规则检查器。

## 2. 角色

第一版：

```text
inspect
scout
p2
p3
p4b
supplement
stop
```

实际启用并验证：

```text
p3
p4b
inspect
stop
```

`scout`、`p2`、`supplement` 有白名单/前置条件，但 v1 dispatcher 尚未启用，调用会明确失败。

## 3. 模型

- Policy：DeepSeek Flash，`phase=policy`
- 高风险审计：GLM-5.3-flash，`phase=policy_audit`
- P3 Editor：DeepSeek Flash
- P3 Final Reviewer：GLM-5.3-flash
- P4b generator：DeepSeek Flash
- P4b judge：GLM-5.3-flash

## 4. 审计

高风险：

- p3 任意 dispatch
- scout/p2/supplement（v1 未启用）

低风险：

- inspect
- stop
- p4b

GLM 只输出：

```json
{"verdict":"approve|reject|revise","risk":"low|medium|high","reason":"...","required_changes":[]}
```

不替代科学 Review。

## 5. Ledger

新增：

```text
policy_runs
policy_steps
```

记录：

- observation hash
- decision JSON
- audit JSON
- action/role/target
- result/error
- cost
- status

## 6. Live 结果

### v4

```text
run: policy-6ba68f4e9a204d6f
action: stop
steps: 1
dispatch: 0
cost: 574 microUSD
v4: unchanged (4 P3 proposals, 9 claims)
```

### shadow stale P3

```text
run: policy-d3f07efc5602459c
step 0: dispatch p3 (audit approve) → 8 claims, accepted_with_limits
step 1: dispatch p4b → inconclusive
step 2: stop
cost: 24,686 microUSD
budget: 50,000
v4 unchanged
```

P4b：

```text
B1 0.5
B2 0.667
B3 1.0
verdict inconclusive
```

## 7. 运行方式

```bash
edara-policy run \
  --workspace ... \
  --mode live \
  --execute \
  --max-steps 4 \
  --budget-microusd 50000 \
  --policy-model-config ... \
  --audit-model-config ... \
  --p3-editor-model-config ... \
  --p3-reviewer-model-config ... \
  --p4b-generator-model-config ... \
  --p4b-judge-model-config ...
```

默认 `--execute` 不存在时只做 dry-run。

## 8. 限制

- v1 只验证 p3/p4b；
- scout/p2/supplement 未启用；
- audit 只看动作风险，不看科学正确性；
- no-progress 只比较连续同签名；
- 没有 runner pause/resume；
- live 验证只跑一次，不能说明 Policy 稳定；
- shadow 是副本，不是 v4。

## 9. 下一步

1. 启用 `p2` / `supplement` 前先做离线/ fake；
2. 做 Policy run pause/resume；
3. 做 UI 的 Policy run 详情；
4. 不要自动在 v4 生成新版本。
