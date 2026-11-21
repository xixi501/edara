# 变更记录（CHANGELOG）

本文记录 E-DARA 架构成型过程中的关键里程碑与协议演进。详细的提交级历史记录可通过 `git log` 查看。

## 2026-11-22：极速交互式研究工作台、闭环交付稳健性与下游实验解耦联调

- **交互式研究工作台重构（`edara-ui`）**：支持无参数启动默认 `./workspaces`；新增 SQLite 文件头与 WAL/SHM 零查询指纹缓存、GZip 压缩、前端 Stale-While-Revalidate 瞬时切页与 `/api/events/{run_id}` SSE 实时流；新增一键模型通道预设装配、一键开题启动向导（`bootstrap -> round 1 -> policy`），以及包含 5 阶段轨道、`0ms` 原文引文溯源与 Markdown/JSON 一键导出的 **成果阅读器（Reader View）**。
- **`ExperimentPlan` 闭环稳定性修复**：对齐 Reviewer `source:*` 检查项对 `ReviewPacket` 准入 `evidence_ids` 的引用域；在 `plan_completion` 中尊重经 `retained_billing_liabilities` 核验覆盖的历史 `unknown_hold_microusd`（不改写账本预占，仅解除虚假 `plan_delivery_liability_open` 阻塞）；支持可配置单账号并发上限 `default_account_capacity`。
- **下游实验系统解耦联调契约（`experiments/downstream_handoff.py`）**：新增 `edara.downstream-experiment-handoff/v1` 导出与 `edara.downstream-result-feedback/v1` 回传接口（CLI `edara-policy downstream-export` / `downstream-feedback` 及 HTTP 路由），无缝对接 `qualified-research-reopen/v1` 上下游重开闭环。

## 2026-11-15：KV 前缀对齐、全局语料对比与仓库收敛

- **Policy 上下文压缩与 KV 前缀缓存优化（`policy-selection-packet/v7` / `bounded-decision/v2`）**：在 `src/edara/framework/policy/selection_packet.py` 与 `observation_projection.py` 中压缩已推进/已评审制品正文、收敛冗余卡片，并通过 `order_selection_packet_for_cache` 稳定静态/半静态前缀顺序以降低长程调用延迟与开销，保持 `v1..v6` 历史包完全不变。
- **Comparator 全局语料可见性**：在 `src/edara/framework/research/candidate_comparison.py` 的 `build_packet` 中注入当前轮次已准入、非排除且未被候选正文引用的 `corpus_evidence`，同步扩展系统提示、`output_schema` 与纠错契约校验，减少通过遗漏邻近论文逃避重复判定的盲区。
- **首条完整闭环交付记录（r40）**：冻结公开课题 `ib-f86a56859279460a3c012c51` 在 62 步自主运行中完成 3 Idea、1 Method、1 Proposal 与 1 Experiment Plan 独立评审并到达 `plan_delivered`（结算 `$0.885508`）。
- **仓库与工作区整理**：精简过时手稿/周报/单步快照 manifest 与废弃 `tools/framework_*` 脚本，以当前五层架构重写权威文档并将 `main` 与开发主线对齐。

## 2026-11-12 – 2026-11-14：多维度闭环定型

- **`stage-rubrics/v9`、`research-design/v3` 与 `design-repair-routing/v4`**：建立锁核心 Gate、允许非核心 `carried_limits` 有条件继承的分阶段评判规范，以及将阻塞项精确路由至局部修补、搜索、外部限制或指定上游重开的返修路由机制；支持跨模型家族（author family）单评审隔离。
- **`startup-contract/v2` 与 `minimal-scope-audit/v2`**：解耦 `problem_scope`、`problem_questions`、`validation_requirements` 与 `optional_extensions`，禁止在开题阶段过早写死实现机制，支持一次有界开题自动修订。
- **`candidate-comparison/v2`**：以“先比较 2 候选、仅双重复时开第 3 候选、首个独立合格即向下推进”的自适应比较模式替代强耦合全量三路门禁；将比较器明确约束为排序参考，保留 R1 `research` 独立 Review 作为唯一晋升权威。

## 2026-11-05 – 2026-11-11：恢复韧性、Idea Portfolio 与预算账本完善

- 引入 `idea-portfolio/v1`（`bottleneck-then-novelty/v1`）及其 `Trusted Yield@3` 确定性 frontier 计算。
- 强化 `execution/` 与 `policy/` 恢复边界：完善短引用协议（`p1..pn` / `e1..en`）、确定性 JSON 闭合符恢复（`json_syntax.py`）、公开论文下载/重定向恢复、`control-cost/v1` 控制成本上限，以及题级累计预算账本与 `outcome_unknown` 隔离。

## 2026-10-13 – 2026-11-04：五层框架重构与核心基准集成

- 完成由早期单一脚本/仓库模型向五层模块化框架（`topic`、`scout`、`research`、`design`、`policy`、`execution`、`experiments`、`bench`、`ui`）的结构迁移（旧版迁移快照归档于 Git 标签 `archive/pre-legacy-retirement-20261020`）。
- 上线 AI Idea Bench (`aiib`) 与 KDD IdeaBench (`ideabench`) 离线适配器、隔离 PDF 解析子进程、以及本地 FastAPI Workbench UI（支持只读懒加载视图与显式运维操控）。
