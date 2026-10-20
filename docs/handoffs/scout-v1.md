# Scout v1 交接

> 状态：**topic 检索 → reference → P1a evidence admission 已完成；live admitted 4 evidence。**
> 代码：`src/edara/framework/scout/`
> UI：`References` 页
> 代码提交：`e0a18dc`、`9842957`（admission）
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

## 7. S-02：evidence admission

新增：

```bash
edara-scout admit --workspace ... --hit-id ... --mode fake/live ...
```

行为：

- 只允许 `status=reference` 的 hit；
- 从 arXiv abs URL 下载 PDF；
- 校验 `%PDF` 与大小；
- 调用 P1a `SliceRunner`：ingest → atomize → link → source review；
- 有 admitted evidence 才把 hit 标 `admitted`；否则 `admission_failed`；
- 不改写已生成的 Proposal。

真实测试（使用用户 Windows 环境变量中的 `DEEPSEEK_API_KEY`）：

- PDF 下载 + Docling 解析：14 sections / 3 selected；
- live admission：**admitted**；
- admitted evidence：4；
- rejected evidence：1；
- relation：1；
- reviews：6；
- 费用：6,053 microUSD；
- hit 状态：`admitted`，paper_id `paper-live-26328e77f0b8`；
- 没有伪造 evidence；
- fake admission 测试通过：`tests/framework/test_scout.py::test_admit_reference_to_p1a_evidence`。

## 8. 删除旧代码后的修复

删除 `literature` 后，P1a PDF ingest 暴露隐藏依赖：

- `p1a/ingest.py` 原先 import `..literature.parser`；
- 已从归档 tag 恢复为 `p1a/parser.py` 与 `p1a/docling_child.py`；
- 只恢复 PDF 解析所需文件，不恢复旧 CLI/存储；
- 真实 PDF 解析已验证 14 sections。

## 9. 下一步

1. 把新 paper/evidence 接入 P2 语料；
2. 重算 canonical/cross/gap/idea（需受控增量，不能直接覆盖旧 proposal）；
3. 再讨论 mid-run supplement。
