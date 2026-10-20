# 夜间开发报告（2026-10-21）

> 约束：无 live 模型调用；不生成 v5；不改 v4 Proposal；不删除用户文件。
> 结果：v4 保持当前正式版本；新增版本锁、Policy planner、UI Versions/Policy、论文隔离、query 离线测试。

## 1. 完成内容

### 版本锁

- 新增 `edara-p3 --allow-new-version`；
- `edara-flow run --new-p3` 同样需要显式 flag；
- 默认拒绝 `--new-proposal` / `--new-p3`；
- 回归测试：`tests/framework/test_version_guard.py`。

### 误入论文隔离

- 新增 `p2_excluded_papers`；
- 新增 `edara-p2 quarantine`；
- v4 中硬件安全论文已标记：
  - paper_id: `paper-live-95fb53903eeb`
  - evidence 保留 6 条；
  - P2 corpus 不包含；
  - UI Evidence 过滤；
- 新增 manifest：`out-of-scope-20261021.json`。

### Policy planner

- 新增 `src/edara/framework/policy/state.py`；
- 新增 CLI `edara-policy plan`；
- 新增 `edara-flow plan`；
- 只读，不执行；
- 当前 v4 返回：

```text
action: stop
reason: P2, P3 and P4b are present and consistent
```

### UI

- 新增 `Versions` 页：
  - 4 个 P3 Proposal；
  - 当前 v4 标记；
  - 历史版本只读。
- Overview 增加 `Policy next action`。
- Evidence 只显示 P2 corpus 内 evidence；
- 当前 v4：
  - 8 papers
  - 38 corpus evidence
  - 9 claims
  - 4 versions

### P3 reviewer 过滤

- 新增 `filter_rubric_ratings`；
- 过滤 provider 额外占位 criterion；
- 回归测试：`tests/framework/test_p3_review_filter.py`。

### Query planner 离线评估

- 新增 `tests/framework/test_query_planner.py`；
- 覆盖：
  - 短 query；
  - CodeBLEU gate；
  - 长派生 query 的低区分度。
- 新增 manifest：`query-planner-offline-20261021.json`。

### 边界文档

- 新增 `docs/handoffs/policy-boundary.md`；
- 明确：
  - `edara-flow` 是固定 pipeline；
  - `edara-policy` 是只读 planner；
  - auto-supplement 是有界 pipeline，不是自主 Policy。

## 2. 测试

```text
197 passed
23 test files
116 test functions/params
UI tests: 9
```

## 3. v4 状态

```text
workspace: scout-row-6215-v3
proposal: p3prop-13a3357553925f6b93a44e42
claims: 9
unknowns: 7
review: accepted_with_limits
scores: 5 / 4 / 5 / 4
P4b: B1 0.833 / B2 1.0 / B3 1.0
```

v1–v3 保留。

## 4. 未做

- live auto 再次验证；
- runner 控制面（start/pause/cancel）；
- Policy 执行器（当前只读）；
- 真实实验 / 人工盲评 / P4c；
- v5。

## 5. 风险

- Policy 仍是 planner，不是 commander；
- `edara-flow full` 的 auto 路径上次是 negative 且需要显式 query；
- UI 当前只展示 v4，历史版本在 Versions 页；
- auto-supplement 仍可能选错论文，但有 relevance gate 和 quarantine。

## 6. 建议下一步

1. 实现 Policy **有界执行器**（只允许 run_p3/run_p4b 等安全动作）；
2. 再实现 runner 控制面；
3. 在 query planner 离线通过后再做 live auto；
4. 不生成 v5，除非用户明确要求。
