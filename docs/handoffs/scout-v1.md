# Scout v1 交接

> 状态：**topic 检索 → reference 记录已完成；尚未进入 evidence。**
> 代码：`src/edara/framework/scout/`
> UI：`References` 页
> 代码提交：`e0a18dc`
> 真实试跑：row-6215 code topic，3 queries / 4 hits / 2 references / 2 rejected / 0 evidence。
> 成本：0 模型调用。

## 1. 范围

Scout v1 只做：

```text
topic
→ 查询计划
→ arXiv metadata 检索
→ 去重
→ relevance screening
→ scout_hits / reference_uses
```

不做：

- PDF 下载；
- Atomizer；
- Linker；
- source-fidelity review；
- evidence admission；
- Proposal claim。

## 2. 三种状态

```text
SearchHit
  ├─ reference  → 只用于背景/nearest work，不能支撑 claim
  ├─ rejected   → 保留在 scout_hits，不进 reference_uses
  └─ evidence_candidate（未来）
        → PDF → P1a → Atomize → Link → Review → Evidence
```

`evidence=0` 是审计字段，不是失败。

## 3. 数据表

- `scout_queries`
- `scout_hits`（含 `relevance`、`status`）
- `reference_uses`

没有写 `evidence`、`relations`、`claims`。

## 4. CLI

```bash
edara-scout run --workspace ... --topic ... --mode live --max-results 4 --max-queries 3
edara-scout status --workspace ...
edara-scout references --workspace ...
```

`--mode fake` 用于测试，不联网。

## 5. UI

`References` 页：

- 显示 query、source、结果数；
- 显示 reference/rejected；
- 顶部明确写 **Reference only — not evidence**；
- 不提供“加入 evidence”按钮。

## 6. 限制

- 查询计划仍是确定性短语，不是 LLM 规划；
- relevance 是词项匹配，不是语义判断；
- 只有 arXiv；
- 没有 PDF 获取、许可、去重 DOI/版本；
- 没有把 references 接入 P2/P3。

## 7. 下一步

1. 真实 run 使用 Scout 结果人工选 paper；
2. 选中 paper 走 P1a evidence admission；
3. 再讨论 mid-run supplement。
