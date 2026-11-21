# E-DARA 里程碑与任务清单（Tasks & Milestones）

## 已完成核心里程碑

- [x] **五层闭环协议合流**：完成开题契约与范围审计（`startup-contract/v2`、`minimal-scope-audit/v2`）、全局语料候选比较（`candidate-comparison/v2` + `corpus_evidence`）、跨阶段监督与返修路由（`research-design/v3`、`design-repair-routing/v4`）、分阶段评审准则（`stage-rubrics/v9`）及控制成本护栏（`control-cost/v1`）。
- [x] **KV 前缀缓存压缩与单题闭环贯通（2026-11-15）**：上线 `policy-selection-packet/v7`（`bounded-decision/v2` 前缀排序）；在 KDD IdeaBench 公开课题上全自主走通 `Idea → Method → Proposal → Experiment Plan` 并达成 `plan_delivered`（`\$0.8855`）。
- [x] **确定性预检、锚点保留与去偏评估接入（2026-11-19）**：保持历史契约兼容，新增可选 `stage-rubrics/v10` + `preflight-audit/v1`、`design-preservation/v1` 修订锚点护栏及 `decomposed-pairwise-eval/v1` 五维双向去偏评估器。
- [x] **极速交互式工作台、闭环修复、下游联调与开源文档体系重构（2026-11-22）**：
  - 修复 `ExperimentPlan` 评审 `source:*` 引用域与已覆盖预占收尾放行，支持可配置单账号并发容量；
  - 完成 `edara-ui` 零参数启动、SQLite 指纹毫秒级缓存、瞬时切页、SSE 进度流、一键配模/开题向导与杂志级 **成果阅读器（Reader View）**；
  - 完成 `edara.downstream-experiment-handoff/v1` 与 `edara.downstream-result-feedback/v1` 下游自动实验解耦接口，并全面重写仓库开源门面与技术文档。

---

## 当前推进待办

- [ ] **跨 10 领域 `Benchmark-50` 多宿主分波次评测**：在 `Direct`、`AI-Scientist-v2`、`EvoScientist` 与 `E-DARA` 四类宿主上完成分波次对照与三评委交叉盲评，汇总可信度、新颖度与成本收益表。
- [ ] **上下游自动实验全闭环联调**：基于 `downstream-export` / `downstream-feedback` 与外部代码实验执行系统开展多轮实证迭代验证。
