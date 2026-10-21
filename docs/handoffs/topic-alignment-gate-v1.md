# Topic Alignment Gate v1

> 状态：Phase 1 确定性 Gate + Phase 2 Topic Panel + Phase 3 v2 candidate 已实现；P4b replan 与 UI 尚未完成。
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

## Phase 2/3 已实现

- `topic/review.py`：Topic Alignment Reviewer、3 人 panel、`review_panels/review_votes`；
- P2 `P2Decider` 可接 `AlignmentPanel`，非 aligned 不 promote；
- P3 `P3Runner` 在 Final Review 前跑 panel，非 aligned 直接 `topic_misaligned`；
- `design/rubrics_v2.py`：v1 + 6 条新 criteria，`v2-candidate` 只注册 draft，不激活；
- `policy/cli.py` 增加 `--alignment-model-config`（可重复 3 次）；
- `policy/runtime.py` 支持 `alignment_model_configs`。

## 尚未实现

- Experiment Readiness Reviewer（已加 prompt/可注入 P3Runner，但 CLI/Dispatcher 尚未完整接线）；
- Claim–Evidence Auditor（已加 prompt/可注入 P3Runner，但 CLI/Dispatcher 尚未完整接线）；
- 第三模型 arbiter / 人类仲裁 UI；
- P4b negative：当前已改为 `p4b_negative` 状态，尚未自动 replan/revise；
- UI Review Inbox；
- 3 个 GLM reviewer 仅作 replay；P2 live 为 2 DeepSeek + 1 GLM，仍不是 3 家族；
- P2 replan 已被 Gate 阻断（当前 topic），但没有自动生成新的 aligned P2；
- live panel 验证。

## 测试

- `tests/framework/test_topic_contract.py`
- `tests/framework/test_review_panel.py`

## 注意

当前 Gate 是**确定性 RQ 映射**，不是语义对齐。  
它只能阻止“完全没引用 RQ”的 Proposal；不能判断 RQ 是否被实质回答。  
下一阶段必须用 Topic Alignment Reviewer 替换/补强这一层。
