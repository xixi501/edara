# Topic Alignment Gate v1

> 状态：Phase 1 已实现；Panel/仲裁/Rubric v2 尚待实现。
> 目标：阻止 P2/P3 在没有回答 TopicBrief 的情况下继续。

## 已实现

### TopicContract

`src/edara/framework/topic/contract.py`

- 冻结最新 `topic_briefs`；
- 生成稳定 `rq-1`…`rq-N`；
- 保存 `user_topic`、`out_of_scope`；
- 同一 workspace 只冻结一次，不重写。

### P2

- `P2Runner` 启动时 `ensure_from_brief`；
- `P2GapDraft` / `P2IdeaDraft` 增加 `rq_ids`；
- Gap 和 Idea prompt 带 `topic_contract`；
- `p2_gaps.rq_ids` / `p2_ideas.rq_ids` 持久化；
- `P2Decider` 只允许 cite 合法 RQ 的 accepted idea；
- 没有合法 RQ 时抛 `topic_mapping_missing`，不 promote。

### P3

- `P3Runner` 启动时确保 contract；
- Editor prompt 带 `topic_contract`；
- `ProposalDraft.rq_coverage` 必须覆盖全部 `rq_ids`；
- 缺失 coverage 时 proposal 标 `incomplete`，Final Reviewer 不能把它变成 accepted。

### Review Panel Aggregation

`src/edara/framework/domain/review.py`

- 空 panel → `insufficient`；
- 任一 `misaligned` → 硬阻断；
- `aligned` 需要多数且无 misaligned；
- 其余 → `partially_aligned` + arbitration。

## 尚未实现

- Topic Alignment Reviewer prompt/client；
- Experiment Readiness Reviewer；
- Claim–Evidence Auditor；
- 3 模型投票与第三模型/人类仲裁；
- Rubric v2；
- P4b negative → replan/revise；
- UI Review Inbox。

## 测试

- `tests/framework/test_topic_contract.py`
- `tests/framework/test_review_panel.py`

## 注意

当前 Gate 是**确定性 RQ 映射**，不是语义对齐。  
它只能阻止“完全没引用 RQ”的 Proposal；不能判断 RQ 是否被实质回答。  
下一阶段必须用 Topic Alignment Reviewer 替换/补强这一层。
