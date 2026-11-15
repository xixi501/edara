# E-DARA 演进路线图

## 当前所处阶段

系统五层工程闭环已经打通并验证至 `plan_delivered`：
- **协议层完备**：开题范围（`startup-contract/v2`、`minimal-scope-audit/v2`）、多方向比较与语料全局比对（`candidate-comparison/v2` + `corpus_evidence`）、设计监督与定向返修路由（`research-design/v3` + `design-repair-routing/v4`）、阶段 Rubric（`stage-rubrics/v9`）及 Policy 上下文压缩 / KV 前缀对齐（`policy-selection-packet/v7` + `bounded-decision/v2`）已全部并入主线。
- **单题闭环贯通**：最新探针已能自主走完开题、证据检索与准入、候选 Idea 比较与独立评审、Method 推进、Proposal 通过、直到 Experiment Plan 通过并交付（`plan_delivered`）。

但**工程闭环贯通 ≠ 科研效果已被定量证明**。当前最重要的下一步是以“先实证效果、再抽象挂载层”的顺序推进：

## 第一阶段：系统级 Benchmark 实证评测（近期主线）

在固定配置下运行受控的多课题对照实验（主要依托 KDD IdeaBench 与 AI Idea Bench）：
1. **对照组对比**：在同一批课题、文献边界和预算上限内对比 `system`（完整 E-DARA 五层闭环）、`direct`（单模型直接生成）及外部科研 Agent 基线（如 `evoscientist`、`ai-scientist-v2`）。
2. **双维度衡量**：
   - **可信与合规维度**：事实来源引用闭合率、无捏造结果/超边界声明比例、独立 Review 一次/经修通过率、`unknown`/异常状态隔离率与微美元级单位成本。
   - **新颖性与信息增益维度**：`corpus_evidence` 介入后的重复识别准确度、专家盲审与结构化对照指标、`OfficialSemanticScorer`（DeBERTa-xlarge-mnli BERTScore / ROUGE / BLEU）辅助参考及新颖方向收敛效率。

## 第二阶段：提炼可挂载的“可信 + 新颖”能力插件（中期目标）

在第一阶段拿到清晰消融收益后，将最有效的机制从当前重型状态机中解耦，形成可挂载到任意通用 LLM / Agent（如编码助手、通用研究助手）的轻量能力层，包括：
- **可信约束中间件**：来源准入边界校验、未证假设标记、独立异源审稿协议与防循环自证门禁；
- **Grounded Novelty 检校协议**：面向主题已准入语料库的近邻工作对比卡片（Contrast Basis）与分阶段设计返修路由；
- **受控上下文包格式**：KV prefix cache 友好的状态摘要与确定性动作预算护栏。

## 推进门禁

- 未完成真实多课题对照前，不提前将未验证的 heuristic 固化为外部抽象接口。
- 所有新增功能或协议演进不得破坏既有 SQLite 事实不变量、独立审稿隔离边界或微美元计费审计。
