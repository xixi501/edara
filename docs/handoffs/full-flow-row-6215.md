# row-6215 完整真实流程交接

> 状态：**v1 完整流程 + 7-paper supplement + targeted retarget + auto-supplement + v4 版本化重跑完成；四个 Proposal 都保留；人工盲评未做。**
> Workspace：`D:/E-DARA-framework-data/bench-rows/scout-row-6215-v3`
> 费用：96,112 microUSD（v1）；v4 后 244,531 microUSD
> 模型：DeepSeek Flash + GLM/AutoDL reviewer
> 日期：2026-10-20（v2 2026-10-21）
> 代码提交：`223feaa`（P3 版本化重跑）

## 1. 这条流程验证了什么

```text
Scout:
  topic -> arXiv reference -> JaCoText
  → reference-only 记录

S-02:
  JaCoText PDF -> P1a ingest/Atomize/Link/Review
  → 4 admitted evidence / 1 rejected

P2:
  5 row papers + JaCoText = 6 papers
  → 28 evidence / 8 mechanisms / 8 cross edges
  → 3 gaps / 3 ideas / 3 idea reviews
  → 1 method / 1 promoted / 1 pruned
  → Decision Brief

P3:
  → 6 claims / 8 unknowns
  → accepted_with_limits

P4b:
  → B1 2-1-0, B2 3-0-0, B3 3-0-0
  → provisional_positive
```

这条流程不是“有人给了 5 篇 PDF 然后手工拼 Proposal”，而是：

> **检索到的新论文经过 evidence admission，进入跨论文图，再被 Proposal 引用。**

## 2. 成本与规模

| 阶段 | 费用 microUSD |
|---|---:|
| P1a admission | 6,053 |
| P2 six-paper graph | 64,616 |
| P3 Proposal | 11,101 |
| P4b baseline | 14,342 |
| **合计（v1）** | **96,112** |

调用：47 个 received calls。

## 3. Proposal 结构

- proposal_id：`p3prop-ab787710d78f434b1666d05c`
- SHA256：`fd33b080…27ea41`
- claims：6
- claims with evidence：6/6
- evidence coverage：1.0
- unknowns：8
- falsifier：有
- prospective：是
- review：`accepted_with_limits`

Final Reviewer 分数：

```json
{"falsifiability": 5, "grounding": 4, "readability": 5, "traceability": 4}
```

明确限制：

- 模型/规模/预算未定；
- 相关性阈值/饱和阈值未定；
- Java CONCODE 测试覆盖未知；
- 数据泄漏/记忆化未安排检验；
- 饱和点估计的不确定性传播未定义。

## 4. 评估结论

### 通过

- 全链路真实完成；
- 新检索论文进入 evidence graph；
- Proposal claim 有 exact quote 与 evidence ID；
- Proposal 明确 unknowns 和反证条件；
- P4b 自动 baseline 正向；
- UI 可查看 proposal/references/rubrics。

### 不能声称

- Proposal 科学上正确；
- 优于现有方法；
- 实验可复现；
- 有人类盲评；
- 多 topic 泛化。

P4b 只是一个 model judge，B1 preference 0.667，n=3，不构成质量定论。

## 5. 发现的问题

1. P2 第一次因 `AUTODL_API_KEY` 未注入而中断；恢复后从已有语料继续，费用累计 64,616。
2. P1a PDF parser 在删除旧 `literature` 后暴露隐藏依赖；已恢复为 `p1a/parser.py` + `p1a/docling_child.py`。
3. Scout 查询规划仍是确定性短语；relevance 仍是词项匹配。
4. 新 paper 进入后 P2 是全量重算，不是真正增量 stale/recompute。
5. 没有 P3 之前的 human gate；Proposal 生成后只能审阅，不能阻断。

## 6. v2 版本化重跑（2026-10-21）

P2 supplement 后，用 `--new-proposal` 重跑 P3：

```text
v1: p3prop-ab787710d78f434b1666d05c
    6 claims / 8 unknowns
    scores 5/4/5/4

v2: p3prop-f198ee53d81d6a02ecfcca98
    8 claims / 7 unknowns
    scores 4/4/5/4
```

v1 已写入：

```text
p3_proposal_archive
proposal_v1.md
proposal_v1.json
p4b_baseline_report_v1.md
p4b_baseline_report_v1.json
```

v2 P4b：

```text
B1: 2 wins / 0 losses / 1 tie  (0.833)
B2: 2 wins / 1 loss / 0 ties   (0.667)
B3: 3 wins / 0 losses / 0 ties (1.0)
verdict: provisional_positive
```

对比：

| 指标 | v1 | v2 |
|---|---:|---:|
| claims | 6 | 8 |
| unknowns | 8 | 7 |
| falsifiability | 5 | 4 |
| prospective | true | false |
| B1 preference | 0.667 | 0.833 |
| B2 preference | 1.0 | 0.667 |

结论：v2 更完整，但 falsifiability/prospective 退步，B2 下降；不能因为 B1 提升就说 v2 更好。

## 7. 下一步建议

1. 让 P2 支持**受控增量**：新增 evidence 后标记受影响 gap/idea/method stale，而不是从头再来。
2. 加入 Policy 触发的 mid-run supplement：
   - trigger；
   - target；
   - max new papers；
   - 预算；
   - 最多 1 次/分支。
3. 之后再谈 P4c 或人工盲评。

## 8. v3（targeted retarget 后）

```text
v3: p3prop-15be88fc01beee6880122ba8
    11 claims / 6 unknowns
    scores 4/3/4/4
    accepted_with_limits
```

P4b v3：

```text
B1: 3-0-0 (1.0)
B2: 2-1-0 (0.667)
B3: 3-0-0 (1.0)
```

v2 已保留为：

```text
proposal_v2.md/json
p4b_baseline_report_v2.md/json
```

v3 的 grounding 从 4 降到 3，不能因为 B1=1.0 就说更好。

## 9. v4（auto-supplement 后）

```text
v4: p3prop-13a3357553925f6b93a44e42
    9 claims / 7 unknowns
    scores 5/4/5/4
    accepted_with_limits
```

P4b v4：

```text
B1: 2-0-1 (0.833)
B2: 3-0-0 (1.0)
B3: 3-0-0 (1.0)
```

v3 已保留为：

```text
proposal_v3.md/json
p4b_baseline_report_v3.md/json
```

v4 恢复了 falsifiability/readability 5，B2 回到 1.0；但 prospective 仍为 false。

## 10. 结论

**系统第一次完成“检索论文 → 证据 admission → 跨论文图 → 完整 Proposal → baseline 评估”的真实闭环。**

这条闭环可以作为后续系统开发的集成基线，但不能作为科学有效性证明。
