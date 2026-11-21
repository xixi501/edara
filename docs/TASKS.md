# E-DARA 任务清单

## 已完成里程碑

- [x] **五层闭环协议合流**：完成 `startup-contract/v2`、`minimal-scope-audit/v2`、`candidate-comparison/v2`、`research-design/v3`、`stage-rubrics/v9`、`design-repair-routing/v4` 与 `control-cost/v1`。
- [x] **KV 前缀缓存对齐与全局语料可见性（2026-11-15）**：实现 `policy-selection-packet/v7`（`order_selection_packet_for_cache` / `bounded-decision/v2`）压缩冗余上下文与历史卡片，并在 `research/candidate_comparison.py` 注入未被候选直接引用的 `corpus_evidence`。
- [x] **单题闭环验证（r40，2026-11-15）**：KDD IdeaBench 冻结公开课题 `ib-f86a56859279460a3c012c51` 在无人工干预下经 62 步产出 3 个 Idea、1 个 Method、1 个 Proposal 与 1 个通过独立评审的 Experiment Plan，到达 `plan_delivered`（结算 `$0.885508`）。
- [x] **仓库与工作区整理**：精简过时历史文档、无效 `tools/framework_*` 脚本、过期单步 manifests，并统一归档与分支对齐。
- [x] **外挂实证能力主仓库分阶段接入（2026-11-19）**：保持 `v1..v9` 历史契约不可变，接入 opt-in `stage-rubrics/v10` + `preflight-audit/v1`（外部未入库实体扫描、跨字段一致性与 `ExperimentPlan` `att-02` 同源对照覆盖）、`design-preservation/v1`（多字段修订核心锚点与回归保护），以及 `bench/decomposed_eval.py`（`decomposed-pairwise-eval/v1` 5 维位置去偏对比评估）。
- [x] **极速交互式研究工作台、闭环修复与下游实验联调契约（2026-11-22）**：完成 `ExperimentPlan` 评审引用域与已覆盖预占收尾修复；完成 `edara-ui` 指纹缓存、瞬时切页、一键模型预设/开题向导、SSE 进度流与人类可读 Reader View；完成 `edara.downstream-experiment-handoff/v1` 与 `edara.downstream-result-feedback/v1` 解耦联调接口。

## 当前活跃待办

- [ ] **KDD IdeaBench / AI Idea Bench 多课题受控批跑**：用包含 `v7` + `corpus_evidence` 的最新主线源码运行冻结课题组，收集相比 `direct` 与外部基线（`evoscientist` 等）的可信率、新颖性、通过率与单位成本对照数据。
- [ ] **消融与瓶颈分析**：分析实际运行中的证据利用效率、KV cache 命中改善、`corpus_evidence` 对假新颖候选的拦截效果及失败案例分类。
- [ ] **可挂载“可信 + 新颖”模块抽象设计**：基于实证有效的组件（独立 ReviewPacket 投影、Contrast Basis 比较器、Evidence Admission Gate），设计面向通用 Agent 的轻量 SDK / Skill / MCP 接口原型。
