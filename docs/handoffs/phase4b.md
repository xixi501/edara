# Phase 4b 交接：Baseline 价值验证

> 状态：**P4b 单 topic 8/9 provisional_positive；3-topic multi-topic 结果为 2 positive / 1 inconclusive；总体 B1 6胜2负1平、B2 7胜2负、B3 9胜；人工盲评 deferred；P4c/P5 未启动。**
> 日期：2026-10-20
> 代码提交：`a89fed4`（P4b 主体）、`f86a626`（B1 evidence-fair）、`bcf6d82`（random order / final 8/9）、`a1371f8`（multi-topic harness）、`3c46abe`（bench adapter / cleanup）、`8e1d176`（3-topic run / provider normalization）、`537fd04`（run-row pipeline）
> 工作区：`runtime-data/p2-local-20261020-01`
> P4b 花费：**164,921 微美元**（含单 topic 58,880 + 3-topic 106,041；cap 1,000,000/次）
> P1+P2+P3+P4a+P4b 合计：**478,292 微美元**

## 1. 目的

回答一个核心问题：

> 这套 P1→P2→P3 流程，是否比“同样材料一次丢给强模型”更好？

不是只问 Proposal 是否可读，而是问相对 baseline 的增量价值。

## 2. 对比对象

| 对象 | 说明 |
|---|---|
| EDARA | P3 Proposal，12 claims/6 evidence/14 Rubric |
| B1 | 同一 evidence/gap/idea/method，一次性强模型生成 |
| B2 | P2 Decision Brief 直接当 Proposal |
| B3 | 同一问题但**不给 evidence ID**，一次性生成 |

## 3. 结构指标

| proposal | claims | with evidence | coverage | unknowns | falsifier | prospective |
|---|---|---|---|---|---|---|
| EDARA | 12 | 12 | 1.000 | 7 | true | true |
| B1 | 23 | 23 | 1.000 | 7 | true | true |
| B2 | 0（brief） | 0 | 0.000 | 0 | true | true |
| B3 | 12 | 0 | 0.000 | 6 | false | false |

EDARA 的优势不是“更长”，而是：

- 12/12 claims 绑定 evidence；
- 6/6 evidence 覆盖；
- unknowns 明确；
- falsifier + prospective 语言都有；
- B3 无证据、无 falsifier；B1 也绑定证据并写 prospective，但 claim 数为 23、结构更散；B1 仍赢下 1 次。

## 4. 盲评结果

- 独立 GLM judge；
- 每个 baseline 3 次，共 9 次 pairwise；
- A/B 顺序交替，隐藏来源；
- 结果：

| baseline | wins | losses | ties | preference |
|---|---|---|---|---|
| B1 | 2 | 1 | 0 | 0.667 |
| B2 | 3 | 0 | 0 | 1.0 |
| B3 | 3 | 0 | 0 | 1.0 |

合计 **8/9** 选择 EDARA；B1 有 1 次 baseline 胜出。
这是强信号，但仍是 **provisional**：单 judge、单 topic、3 repeats，不是人评。

## 5. 结论

- EDARA 相对 B1/B2/B3 有结构性优势；
- 盲评也一致偏好 EDARA；
- 但不能说“科学上更好”或“已经证明”；
- 需要多 topic、第二个 judge、人工盲评来确认；
- P4c 真实实验仍不应立即启动。

## 6. 限制

- 自动 judge ≠ 人工盲评；
- 单 topic/单语料；
- B2 没有结构化 claims，结构指标只是近似；
- 8/9 仍可能包含 judge/风格偏差，不能当作稳定泛化；B1 的 1 次失败是反例；
- 没有实验；P4c/P5 未启动。

## 7. Multi-topic harness

已实现 `edara-p4b multitopic --topics <manifest>`：

- manifest 的每个 topic 指向一个真实 P3 workspace；
- 逐 topic 跑 B1/B2/B3；
- 汇总 per-topic verdict 与 overall preference；
- 不合成 topic，不把单 topic 结果外推。

已实际运行 **3 个 topic**：

| topic | verdict | B1 | B2 | B3 |
|---|---|---|---|---|
| 3d-language-field | provisional_positive | 2/3 | 3/3 | 3/3 |
| medical-segmentation | provisional_positive | 3/3 | 2/3 | 3/3 |
| rl-general-agents | inconclusive | 1/3（1 tie） | 2/3 | 3/3 |

总体：B1 6胜2负1平（0.722），B2 7胜2负（0.778），B3 9胜（1.0）。
`row-6215`（code generation）已 materialize，但尚未跑 P2/P3；因此目前是 3 个 topic，不是 4 个。

真实数据来源：AI Idea Bench 2025 public `target_paper_data.json` + `Idea_bench_data.zip`，用 HTTP Range 只抽取所选 PDF，未整包下载 31GB，未读取 answer。

新增 topic 成本：

| topic | P2 | P3 |
|---|---:|---:|
| medical-segmentation | 84,223 | 12,128 |
| rl-general-agents | 55,799 | 8,389 |

真实 PDF 暴露出 provider 格式差异，已做有界归一化：

- Atomizer 的 null 标量 -> `""`；
- Canonicalizer 的 `mechanism/name` -> `canonical`；
- CrossLinker 的字符串 `conditions` -> 单元素数组。

这些归一化有 3 个独立 tests；不改变 evidence 绑定或 Review 语义。

## 8. AI Idea Bench row adapter

新增 `edara-bench`：

- 只接受 `edara.ai-idea-bench-case/v1` 的 `development` public case；
- 严格字段白名单，`answer`/private 字段直接拒绝；
- 校验 3–5 篇 references；
- `materialize` 把论文复制到独立 `inputs/`，生成 `row.json`；
- `papers` 输出可直接交给 `P2Runner` 的 PaperSpec 列表。

新增 `edara-bench run-row`：`row.json → P2 → P3 → P4b` 一键执行，fake/live 共用同一路径；7 个 adapter tests。真实 3 个 row 已跑；row-6215 待跑。

## 9. 下一步

1. **补第 4–5 个 topic**：`row-6215` 已准备，只差 P2/P3；再选 1 个不同领域；
2. **人工盲评**：有人力后做，用于把 v3 sandbox 和 P4b 结论提升；
3. **P4c 真实实验**：在 value 和多 topic 都通过后再做；
4. 不自动进入 P5。

## 10. 回滚

- P4b 只追加 `p4b_*` 表、报告；不改 P3 Proposal/证据/费用；
- 回滚代码提交即可；报告保留。
