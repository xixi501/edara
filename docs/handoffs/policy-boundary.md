# 固定流水线与 Policy 的边界

> 目的：防止把“可复现制版流水线”误称为“自主 Policy”。

## 1. 当前三类东西

### A. Reproducible pipeline

```text
edara-bench run-row
edara-flow full
edara-flow run
```

特点：

- 固定顺序；
- 输入/阶段/输出明确；
- 适合复现当前版本；
- 不做自由选择；
- 不是 Policy。

### B. Policy inspector / bounded loop

```text
edara-policy plan --workspace ...
edara-policy run --workspace ... [--execute]
```

特点：

- `plan` 只读；
- `run` 使用 DeepSeek 决策，`--execute` 时有界派发；
- 高风险动作经 GLM 审计；
- 当前 v1 live 启用 p3/p4b；p2/supplement 是 fake 接线。
- 当前动作集合有限：
  - run_scout
  - run_p2
  - run_p3
  - run_p4b
  - wait_supplement
  - stop
- 不是自主 agent。

### C. Experiment loop

当前已经有一个**有界**循环：

```text
Policy -> choose -> validate/audit -> act -> observe -> choose ...
```

p2/supplement 已接线，但 live 只验证 p3/p4b；仍不是全自动补证。

现有 `auto-supplement` 是：

```text
finding trigger -> fixed sequence
```

它是 bounded pipeline，不是 Policy。

## 2. 当前 v4 的 policy 结果

```text
action: stop
reason: P2, P3 and P4b are present and consistent
```

说明：

- v4 被识别为一致；
- 不应自动生成 v5；
- 继续开发不能以“让 policy 动起来”为理由绕过版本锁。

## 3. 固定工作流风险

高风险：

- 把 `edara-flow full` 当作自动科研；
- 每次 trigger 都跑完整 Scout/admission/retarget；
- 每次 retarget 都生成新 P3；
- 用 query override 让 auto 看起来成功；
- 用 P4b 分数决定是否继续，而不是科学标准。

缓解：

- version guard；
- policy 只读；
- v4 冻结；
- auto 必须 bounded；
- 不把 P4b 当人类评审；
- 不自动生成 v5。

## 4. 下一步开发原则

1. 先做 Policy 的**只读决策质量**；
2. 再做 Policy 的**有界执行**；
3. 每次执行必须有：
   - 明确 action；
   - 预算；
   - stop condition；
   - 版本影响说明。
4. 不允许 Policy 无限循环；
5. 不允许 Policy 直接用模型输出改状态；
6. 不允许跳过 evidence/source review。

## 5. 当前结论（2026-10-21 live 后）

系统目前是：

> 可复现 pipeline + 有界 DeepSeek PolicyLoop + GLM 高风险审计 + 有界 auto-supplement。

不是：

> 无限制自主科研 agent。

后续任何“Policy 执行”功能，都必须先证明它比固定 pipeline 多做了什么，否则只是给固定流程换名字。
