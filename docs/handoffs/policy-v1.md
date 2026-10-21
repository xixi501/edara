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
p2
supplement
p3
p4b
inspect
stop
```

`p2` 有 fake shadow：`policy-efeeac12925b46c1` 重建 brief 后 stop；`supplement` 有 fake 接线测试，shadow 因 workspace 模式不匹配未完成。live 只验证了 p3/p4b。`scout` 仍未启用。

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

- live 只验证 p3/p4b；p2/supplement 是 fake 接线测试；
- scout 未启用；
- pause/cancel 是协作式，只在 step 边界生效；
- audit 只看动作风险，不看科学正确性；
- no-progress 只比较连续同签名；
- 没有 runner pause/resume；
- live 验证只跑一次，不能说明 Policy 稳定；
- shadow 是副本，不是 v4。

## 9. Runtime v2

已加：

- `policy_runs.owner_id / lease_expires_at / heartbeat_at`；
- 单 owner lease，第二个 worker 被拒绝；
- `policy_steps.idempotency_key` 唯一索引；
- `reserved_microusd`，action 执行前预留、执行后结算；
- 实际 action 成本超过预算时状态为 `budget_exceeded`；
- 全流程 step 边界 heartbeat。

限制：

- 失败重试的 attempt 还没有 UI；
- 进行中的模型调用不能中断；
- 旧步骤的 idempotency_key 为空，不参与唯一约束。

## 10. Crash-safe dispatch

- dispatch 前先写 `policy_steps(status=reserved)`，并保存 artifact baseline；
- dispatch 成功后 update 同一行；
- resume 时 reserved/running 行不会被自动重跑；
- 若 baseline 显示 artifact 已增加，标 `done_recovered`；
- 否则标 `unknown`，run 状态 `unknown_step`；
- 只有 `--retry-unknown` 才创建新 attempt；
- 代价：unknown step 需要显式处理，不会假装成功。

测试：

- unresolved reserved → `unknown_step`；
- artifact 已出现 → `done_recovered`，不重复 dispatch。

## 11. Topic Planner / Coverage Judge

- DeepSeek Topic Planner 生成 `topic_briefs`；
- GLM Coverage Judge 生成 `coverage_assessments`；
- 查询复用 canonical `scout/query.py`；
- p2 gate：`papers >= min_papers` 且 `coverage.sufficient`；
- live：`policy-1e4956b886934ef3`，5 个查询方向，3 次 coverage，2 papers；
- 后续 `policy-2ca997d88b6e4a4c`：corpus 12，coverage sufficient，P2 完成（3 gaps/3 ideas/1 method）；动作实际 70,309 超过 50,000 action budget，状态 budget_exceeded；
- 该 run 误收了 1 篇硬件 SoK；已加 relevance>=3 候选过滤。
- 旧的 `scout/runner.py` 重复 `plan_queries` 已删除，统一到 `scout/query.py`。

## 12. Topic intake / Scout / Admit

- `POST /api/topics`（multipart）创建 topic workspace；
- 模式：
  - `scout`：不上传，Policy 可 `scout` 出 reference；
  - `upload`：上传 PDF 后，Policy 先 `intake`；
- `scout` 只产生 `scout_hits`，不产生 evidence；
- `admit` 每次只允许一篇，GLM 审计；
- topic live shadow：
  - run `policy-f51b5ba032a94247`
  - scout → admit EVOR
  - 1 paper / 6 evidence
- upload live：`policy-772ab97845e04d71`，intake 后 corpus 1，evidence 0（等待 P2）；
- upload PDF 只进入 corpus，不自动产生 evidence。

## 15. Pause / Resume / UI

- `p2` live shadow：`policy-7562569505f24366`；
- `supplement` live shadow：`policy-c4d1fc3de60c4ccf`，supplement done → p3 10 claims → stop；
- `edara-policy pause/cancel --run ...` 设置协作式控制状态；
- `edara-policy run --resume RUN` 从下一个 step 继续；
- `policy_runs.config_json` 保存 resume 配置；
- UI Policy 页提供 Pause/Resume/Cancel；Resume 通过本地 subprocess 继续；
- UI 不提供任意 shell；
- UI Start 目前只开放 fake smoke，live 走 API/CLI；
- UI worker 是单进程线程，不再是每次 Resume 起 subprocess。

## 16. 下一步

1. 给 p2/supplement 做 fake shadow；
2. 给 scout 做 reference-only dispatcher；
3. 给 pause/resume 做进程级取消（当前只在 step 边界）；
4. 不要自动在 v4 生成新版本。
