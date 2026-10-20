# P2 受控增量（FF-02）

> 状态：**supplement + impact + targeted retarget 均完成；P3 v3 已生成。Policy auto-supplement 只完成 fake 验证。**
> 目标：新增论文后，不重新 ingest 已有语料，不覆盖旧 P3 Proposal，只重建 P2 派生图。
> 代码提交：`c853992`、`8a4cf1c`、`baa0803`、`24da6c3`（auto-supplement）
> 代码：`src/edara/framework/p2/incremental.py`
> CLI：`edara-p2 supplement`

## 1. 为什么不是“全量重跑”

直接对已有 workspace 再跑 `P2Runner` 会：

- 旧 mechanisms/cross/gaps/ideas/methods 仍在；
- policy 看到非空计数，可能跳过重建；
- 新旧混在一起，无法判断哪些是当前图。

所以 FF-02 采用：

```text
保留 corpus + evidence + P1a reviews
→ 归档旧 P2 派生对象
→ 从空派生表重建
→ 旧 P3 Proposal 不动
```

这是**受控重建**，不是精确的局部节点重算。

## 2. 命令

```bash
edara-p2 supplement \
  --workspace ... \
  --manifest new-papers.json \
  --reason "missing baseline evidence" \
  --mode live \
  --atomize-model-config ... \
  ... \
  --parser-config ...
```

`--manifest` 只包含新增论文；已有 reference_id 会跳过。

## 3. 归档内容

旧对象写入 `p2_derived_archive`：

- briefs
- methods
- ideas
- gaps
- cross edges
- mechanisms / links
- conditions / links
- branches
- merges
- review batches
- p2 idea/method reviews

从 active 表删除，避免旧对象污染新图。

保留：

- `papers`
- `evidence`
- `sections`
- P1a reviews
- P3 Proposal / Rubric Review
- calls / costs / jobs

## 4. 事件

`p2_incremental_events` 记录：

```text
event_id
reason
new_references
archived_counts
status
error
created_at
```

## 5. Live 补证结果

`p2inc-b414ec92b3be4c6a`：

```text
papers: 7
new paper: Will Code Remain a Relevant User Interface...
evidence: 32
mechanisms: 8
cross edges: 8
gaps: 3
ideas: 3
methods: 1
cost: 105,335 microUSD (cumulative)
```

旧 P3 Proposal：

```text
p3prop-ab787710d78f434b1666d05c
accepted_with_limits
6 claims
```

仍然保留，没有被 P2 重建覆盖。

归档旧对象：

```text
briefs 1, methods 1, ideas 3, gaps 3, cross 8,
mechanisms 8, branches 4, reviews 4
```

## 6. Targeted impact

新增：

```bash
edara-p2 impact --workspace ... --paper-id ... --threshold 0.01 [--apply]
```

- 用新 paper 的 admitted evidence 与 gap/idea/method 的 token 重叠；
- 输出 affected IDs；
- `--apply` 只把这些行标 stale；
- 记录 `p2_impact_events`；
- 不自动触发重建。

live probe（threshold 0.01）：

- gap 1；
- idea 2；
- method 1；
- 未 apply。

## 7. 测试

`tests/framework/test_p2_incremental.py`：

- 5-paper fake P2 完成；
- 新增第 6 篇；
- 归档旧 gaps/briefs；
- 重建后 corpus=6；
- 新 gaps/brief 生成；
- archive 和 event 表有记录。

结果：**passed**。

## 8. Targeted retarget（live）

在 7-paper workspace 上：

```text
paper: paper-live-e6f3aa7cf544
threshold: 0.01
affected: gap 1, idea 2, method 1
```

执行：

```text
impact --apply
→ re-review 2 affected ideas
→ re-decide
→ new method pmethod-5d918433759004e04afa
→ method review
→ new brief p2brief-c581c2b31db5d965e307ffe8
```

未重算：

- canonical mechanisms
- cross edges
- gaps
- ideas

保留：

- 旧 method（methods total 2）
- P3 v2 Proposal
- P4b v2 report

代价：只新增 2 次 idea review + method/method review，不是全图重建。

## 9. 限制

- targeted impact 是 token-overlap，不是语义因果；
- 
- 重建所有派生对象，不是只重算受影响节点；
- 重建后需要显式重跑 P3，旧 Proposal 不会自动更新；
- 旧 P2 brief 文件会被新 brief 覆盖，旧内容在 archive 表中；
- 没有自动判断“新 paper 是否真的影响某个 gap”。

## 10. Policy auto-supplement（fake）

新增：

```bash
edara-p2 auto-supplement --workspace ...
```

流程：

```text
检测一个 trigger
→ 创建 p2_supplement_requests
→ Scout 查询
→ 选一篇 reference
→ admission
→ targeted retarget
```

限制：

- 一次一个 request；
- 一次一篇 paper；
- 一次一个 query；
- `--sources` 支持 arxiv/openalex/crossref/semantic_scholar；
- `--min-relevance 3` + CodeBLEU anchor gate；
- 预算 400k；
- 不自动重跑 P3；
- trigger 是 finding code 匹配，不是语义判断。

fake 测试通过。

live 两次：

1. 第一次 `min_relevance` 未启用，自动选中并 admission 了一篇硬件安全论文；  
   该 paper 不在 `p2_corpus`，P2 图未使用，但 evidence 必须保留审计。
2. 增加 `--min-relevance 3` 后重跑，返回 `no_reference`，没有再次误 admission。

修复后 live 成功：

```text
request: p2sup-a96bda3d2f164ac8
selected: Identity or Prompt Noise? A Calibrated Invariance Audit of LLM Code Generation
source: openalex
paper in corpus: yes
affected ideas: 3
new method: pmethod-cc31ee5f114dee92f1d2
new brief: p2brief-66d9ae5e0929c8f6e035e126
status: done
```

成本从 209,591 增至 220,544 microUSD。

当前 P3 v3 / P4b v3 已再次 stale，因为 P2 method/brief 在 auto-supplement 后变了。

## 11. 下一步

1. 用 live 跑一次 supplement；
2. 比较新旧 P2 brief/Proposal；
3. 再实现真正的 targeted stale：只标记受新 evidence 影响的 gap/idea/method。
