# E-DARA 演进路线图（Roadmap）

本文档说明 E-DARA 当前已落地的工程与产品能力边界，以及正在推进的实证评测与生态演进重点。

---

## 1. 当前已就绪能力（Production-Ready Foundation）

1. **五层科研设计闭环（`Idea → Method → Proposal → Experiment Plan`）**：
   - 开题契约与独立范围审计（`startup-contract/v2`、`minimal-scope-audit/v2`）；
   - 时间与防泄漏受控检索、段落级证据准入及全局未引语料对比（`candidate-comparison/v2` + `corpus_evidence`）；
   - 视野隔离独立评审（`stage-rubrics/v9` 及带确定性预检的 `v10`）、设计锚点保留保护（`design-preservation/v1`）与精确缺陷返修路由（`design-repair-routing/v4`）；
   - 微美元精确预占账本、KV 前缀缓存压缩（`policy-selection-packet/v7`）与有界故障恢复。
2. **极速、可实操的交互式研究工作台（`edara-ui`）**：
   - 零参数启动、一键模型预设装配、一键开题全自动推进、SQLite 指纹毫秒级缓存、SSE 实时进度流，以及面向人类阅读与原文引文溯源的 **Reader View（成果阅读器）**。
3. **上下游开源协同生态**：
   - **横向即插即用治理外挂**：已将 L3/L4 核心审计与协同修订能力抽离为独立开源包 [`edara-external-eval`](https://github.com/xixi501/edara-external-eval)（`govern_proposal()` Python API 与 `edara-mvp govern` CLI）；
   - **纵向自动实验解耦闭环**：已内置 `edara.downstream-experiment-handoff/v1` 与 `edara.downstream-result-feedback/v1` 契约，支持外部自动实验执行器消费实验计划并回传实证反馈触发受控重开。

---

## 2. 当前活跃推进主线

### 阶段一：跨领域、多宿主受控实证评测（进行中）
在锁定的跨 10 大学科领域 **Benchmark-50**（`Lit2Test` + `AlphaIdeaBench`）及 `KDD IdeaBench` 上开展分波次多宿主对照实验：
- **多范式宿主覆盖**：对比基座直出（`Direct`）、单线反思型科研 Agent（`AI-Scientist-v2`）、多智能体进化搜索型科研 Agent（`EvoScientist`）与原生 `E-DARA` 系统；
- **交叉盲评与客观台账**：采用三独立裁判双向去偏盲评（`Qwen` / `DeepSeek` / `GLM` 多数决）结合客观确定性机制指标（未核验外部实体压降率、虚假流程包装词清除率、同源混杂对照覆盖率与原生 Schema 保留率）。

### 阶段二：上下游全栈科研闭环联调（下一阶段）
- 将 `edara.downstream-experiment-handoff/v1` 与外部自动化代码实验执行系统做多轮真实课题联调，量化评估“实验证伪/边界受限反馈 → `qualified-research-reopen/v1` 定向修正假设”相比盲目重跑的收敛效率增益。

---

## 3. 长期演进门禁

- **实证先行**：任何新评审启发式或路由规则进入默认配置前，必须在受控多课题盲评中证明净收益且不引入过度缩水退化。
- **不变量守恒**：架构与体验演进始终严守“历史 SQLite 记录只读兼容、独立评审视野隔离、微美元账本精确可核查、未验证假设绝不伪装为已完成实证结果”的底线。
