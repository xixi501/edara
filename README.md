# E-DARA · Evidence-Driven Autonomous Research Agent

<p align="left">
  <img src="https://img.shields.io/badge/python-3.10%2B-245fce?style=flat-square" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/architecture-TreePipeline%20v2.1-257452?style=flat-square" alt="TreePipeline v2.1">
  <img src="https://img.shields.io/badge/storage-32%20SQLite%20Tables-1d4aa4?style=flat-square" alt="32 SQLite Tables">
  <img src="https://img.shields.io/badge/license-MIT-5e6c82?style=flat-square" alt="MIT License">
</p>

**E-DARA**（`e-dara-autoresearch`）是一个**证据受限、跨家族独立评审驱动、可回溯可审计的科研设计智能体框架（v2.1）**。

系统采用 **有界检查点树 + 作用域受限重开 + 三档执行配置（`TreePipelineEngine`, `tree-pipeline/v2`）** 架构，将开题范围契约、多源证据准入与语义蕴含核验、对抗性多方向构思、视野隔离跨家族独立评审、微美元预占账本与收敛式研究工作台解耦，在可控成本与严格可信边界内产出人类可读、可直接交付实验执行的完整科研设计（`Idea → Method → Proposal → Experiment Plan`）。

---

## 为什么需要 E-DARA？

当前自主科研构思系统普遍面临文献幻觉、自写自评、伪新颖、认识论混杂与不可控长程重跑五大瓶颈。E-DARA v2.1 在架构层给出了确定性解法：

| 传统科研 Agent 的常见痛点 | E-DARA v2.1 的架构级解法 |
| :--- | :--- |
| **文献幻觉与越界剧透** | **统一证据准入与蕴含核验（`unified-evidence/v1`）**：多源检索经时间截止与目标防泄漏过滤、RCS 混合重排与并发段落切分后，由跨家族 `EntailmentVerifier` 逐条校验论断与原文引文蕴含关系 |
| **自写自评与同质化审稿** | **全阶段跨家族独立评审（`ReviewPacket` + `require_cross_family=True`）**：隔离作者历史与费用，执行 Substance-before-Style 门禁，支持三评委 + `Arbiter` 与随机翻转成对 Elo 锦标赛 |
| **伪新颖、HARKing 与数据泄漏** | **对抗性构思与认识论隔离**：`ContraCrow` 矛盾挖掘 + `Proximity` 去重 + ShinkaEvolve 新颖性拒绝采样 + `preflight-audit/v2`；`domain/epistemic.py` 严禁预实验阶段出现 `[OBSERVED_DATA]`；家族级 `dataset_split_id` 防确认性复用 |
| **盲目线性重跑或无界失控分叉** | **有界 `fork`-only 检查点树（`TreePipelineEngine`）**：支持 `linear_fast` / `tree_research` / `rsi_closed_loop` 三档配置与 4 维硬熔断，Stage 0–2 凭 `evidence_bundle_sha256` 零重复检索复用 |
| **外部实验反馈劫持与长程崩溃** | **双轨 RSI 信任边界与长程租约**：区分宿主签章 Tier A（`metrics_manifest.json` + `Decimal` 数值锁）与隔离 Tier B（需人工确认 `reopen_triggers`）；`RuntimeService` 30s 心跳、`draining` 安全排空与启动 `reconcile()` |

---

## 系统五层闭环架构（`tree-pipeline/v2`）

```mermaid
flowchart TD
    U["用户输入课题 / 种子 PDF"] --> L1["L1 开题与范围约束 (topic/)<br/>startup-contract/v2 · minimal-scope-audit/v2"]
    L1 --> L2["L2 证据准入与蕴含核验 (scout/, p1a/, unified_evidence.py)<br/>unified-evidence/v1 · RCS 重排 · EntailmentVerifier"]
    L2 --> L3["L3 构思演进、预检与认识论门禁 (research/, domain/)<br/>ContraCrow / Proximity / Pairwise Elo · preflight-audit/v2 · 3-Tag Epistemic"]
    L3 --> L4["L4 跨家族独立评审与归因路由 (design/, research/reviews.py)<br/>stage-rubrics v9/v10 · require_cross_family=True · repair_routing.py"]
    L4 -- "4 级归因 fork 回溯 (research_tree_branches)" --> L3
    L4 -- "通过独立评审 (eligible)" --> L5["L5 树引擎、32 表账本、工作台与下游闭环 (policy/, execution/, storage/, ui/, experiments/)<br/>TreePipelineEngine · RuntimeService · 4-Route UI · downstream-handoff/v2"]
    L5 -- "downstream-result-feedback/v2 (Tier A 自动唤醒 / Tier B 人工确认)" --> L3
```

各层核心模块与不变量详见 [系统架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)。

---

## 30 秒快速上手（交互式研究工作台 `edara-ui`）

### 1. 安装环境

需要 Python `3.10+`，推荐使用独立虚拟环境安装核心框架与工作台依赖：

```bash
git clone https://github.com/xixi501/edara.git
cd edara
pip install -e ".[dev,framework,ui]"

# 可选扩展：本地 PDF 深度解析 / 容器化实验桥接 / Playwright 浏览器测试
pip install -e ".[pdf]"
pip install -e ".[experiments]"
pip install -e ".[ui-test]"
```

### 2. 零参数启动工作台

```bash
edara-ui
```

默认在本地 `http://127.0.0.1:8765` 启动，自动挂载 `./workspaces`（或环境变量 `EDARA_DATA_ROOT`）。历史工作区会自动通过 `storage/readonly.py` 与 `LegacyReadOnlyAdapter` 以严格只读模式挂载（零写入、`409 Conflict` 写保护）。

### 3. 三步完成一次端到端科研设计

1. **一键装配 4 层模型通道与执行配置**：点击左上角 **「🚀 快速启动研究」**，选择预设模板（支持阿里云百炼 / AutoDL 跨家族组合、OpenAI 兼容网关，或**零费用离线体验模式**），并选择执行档位 `execution_profile`（`linear_fast` / `tree_research` / `rsi_closed_loop`）。模型路由收敛为 4 个语义能力层级：`fast_extract`、`author_reasoning`、`review_panel`、`arbiter`（通过 `resolve_legacy_roles()` 向下兼容历史配置）。临时会话 API Key 仅驻留内存，**绝不写入磁盘或数据库**。
2. **输入课题并一键开题**：填写研究方向、约束与预算上限（可选上传种子 PDF），系统通过 `TreePipelineEngine` 自动推进，并通过 SSE 实时推送状态。
3. **阅读成果、检视分支谱系与溯源**：
   - **「研究报告（`#/reader`）」**：展示 5 阶段进度条、**认识论占比条（Epistemic Breakdown Bar）**、`outcome_disposition` 与新颖性验证徽章，以及 `0ms` 原文引文溯源抽屉；支持导出 `.md` 报告或 `/v2` 下游实验契约。
   - **「树演进与过程（`#/process`）」**：展示 **分支演进谱系（Branch Lineage Graph）**、检查点度量、Tier A/B `reopen_triggers`（支持工作台人工确认 Tier B 触发器）、检索证据、方案编辑、独立评审与运行控制；另有 **「批量执行（`#/batches`）」** 与 **「模型与资源（`#/resources`）」** 两个主视图。

---

## 与下游自动实验系统联调（AutoResearch Handoff v2）

E-DARA 通过 `edara.downstream-experiment-handoff/v2` 与 `edara.downstream-result-feedback/v2` 实现与外部实验执行器的双轨可信闭环：

```mermaid
sequenceDiagram
    participant E as E-DARA (TreePipelineEngine)
    participant X as 外部自动实验系统 (Executor)
    E->>X: 导出 handoff.json (edara.downstream-experiment-handoff/v2)
    Note over X: 沙箱代码执行 · 对照与消融 · 生成 metrics_manifest.json
    X->>E: 回传 feedback.json (edara.downstream-result-feedback/v2)
    alt Tier A (宿主只读存储/签名校验 + Decimal 数值锁通过)
        Note over E: empirically_validated=true · 8 步自动唤醒上游 fork 分支
    else Tier B (未签章 observed_metrics)
        Note over E: 强制隔离为 [UNVERIFIED_EXTERNAL_FEEDBACK]<br/>写入不可变 reopen_triggers，待人工确认后方可重开
    end
```

```bash
# 1. 只读导出已通过评审的 ExperimentPlan / Proposal 契约 (v2)
edara-policy downstream-export --workspace /path/to/topic_dir --output handoff.json

# 2. 回传下游实验结果 (v2)，按 Tier A/B 分级校验并记录不可变触发器
edara-policy downstream-feedback \
  --workspace /path/to/topic_dir \
  --feedback-file feedback.json \
  --idempotency-key exp-run-001
```

---

## 命令行工具矩阵（CLI Reference）

| 命令入口 | 用途说明 | 典型示例 |
| :--- | :--- | :--- |
| **`edara-ui`** | 启动交互式研究工作台（4 主路由 + 4 层模型配置） | `edara-ui` 或 `edara-ui --data-root ./my_research --port 8765` |
| **`edara-policy`** | 开题引导、树引擎执行、账本离线核验、交付与 `/v2` 下游联调 | `edara-policy run --workspace <dir> --engine tree --execution-profile linear_fast --execute` |
| **`edara-policy verify-ledger`** | 离线只读核验执行/树/账本不变量 | `edara-policy verify-ledger --workspace <dir> --full` |
| **`edara-bench`** | KDD IdeaBench / AI Idea Bench 受控评测与去偏成对评估 | `edara-bench ideabench-run --case <case.json> --root <dir> --config <cfg.json>` |
| **`edara-scout` / `edara-p1a`** | 独立学术检索与 PDF 解析/证据准入 | `edara-scout --help` / `edara-p1a --help` |
| **`tools/test_runner.py`** | 受控离线回归测试入口（隔离临时目录、零真实 API 计费） | `python tools/test_runner.py run -- tests/framework/ -q` |

---

## 仓库目录结构

```text
edara/
├── src/edara/framework/
│   ├── domain/         # 核心契约、3 标签认识论校验 (epistemic.py) 与 Decimal 数值锁 (numeric_lock.py)
│   ├── topic/          # L1: 开题契约 (startup-contract/v2) 与独立范围审计
│   ├── scout/          # L2: 异步多源检索 (AsyncMultiSearchClient)、Query 规划与 RCS 混合重排
│   ├── p1a/            # L2: Cache-First Docling 解析、段落级准入与跨家族 EntailmentVerifier
│   ├── research/       # L3/L4: ContraCrow/Proximity/Elo 构思、preflight-audit/v2、盲审与返修路由
│   ├── design/         # L4: 分阶段评审准则 (stage-rubrics v2..v10)
│   ├── policy/         # L5: TreePipelineEngine (tree-pipeline/v2)、3 表 DAG、unified-evidence/v1、verify_ledger & CLI
│   ├── execution/      # L5: RuntimeService (心跳/排空/reconcile)、写时收据校验、StateProjectionCache 与有界纠错
│   ├── providers/      # HTTP/2 连接池、EndpointCircuitBreaker 与传输韧性 (resilience.py)
│   ├── storage/        # 只读 SQLite 防线 (readonly.py) 与历史库兼容投影 (legacy_ro_adapter.py)
│   ├── experiments/    # L5: 实验事实/资源表、dataset_split_id 防泄漏与 downstream-handoff/v2
│   ├── bench/          # 评测适配器 (KDD IdeaBench, AIIB, decomposed-pairwise-eval/v1)
│   └── ui/             # 4 主路由 FastAPI 工作台、4 层路由 profiles.py、Branch Lineage Graph 与 Epistemic Bar
├── docs/               # 权威架构规范、运维恢复手册、ADR 决策记录与演进路线（docset.json 闭集 13 篇）
├── evaluation/         # 评测协议说明、feature-registry-v1.json 与外部技能来源许可清单
├── tests/              # 全套离线单元、树引擎/只读契约、与 Playwright 浏览器自动化测试
└── tools/              # 受控测试运行器 (test_runner.py)、特性注册表校验与归档工具
```

---

## 配套开源生态

- **[`edara-external-eval`](https://github.com/xixi501/edara-external-eval)** —— **可信与组合新颖性外挂治理中间件（Trustworthy & Novelty Middleware）**  
  将 E-DARA L3/L4 的核心事实核查、未核验实体拦截、同源混杂对照补齐与多字段协同修订提炼为零侵入独立 Python/CLI 包（`govern_proposal()` / `edara-mvp govern`），可即插即用挂载于 `AI-Scientist`、`EvoScientist` 或任意自定义科研 Agent 之后。

---

## 文档导航

| 文档 | 内容概览 |
| :--- | :--- |
| **[架构规范 (`docs/ARCHITECTURE.md`)](docs/ARCHITECTURE.md)** | 四大核心不变量、v2.1 五层数据流、`<=32` 表收敛拓扑与门禁契约 |
| **[操作与恢复手册 (`docs/OPERATIONS.md`)](docs/OPERATIONS.md)** | 4 主路由工作台、4 层配模、CLI 运维、`verify-ledger`、故障恢复与 `/v2` 下游联调 |
| **[评测协议 (`evaluation/README.md`)](evaluation/README.md)** | KDD IdeaBench / AIIB / 去偏成对盲评、v2.1 科学门禁与 Feature Registry 校验 |
| **[架构决策记录 (`docs/CONTEXT.md`)](docs/CONTEXT.md)** | 核心 ADR（ADR-001..009，含 TreePipelineEngine 与 32 表收敛决策） |
| **[演进路线图 (`docs/plan.md`)](docs/plan.md)** & **[任务清单 (`docs/TASKS.md`)](docs/TASKS.md)** | v2.1 Phases 0–4 完成基线与后续 §7.3 / Benchmark-50 / RSI 实证计划 |
| **[贡献指南 (`CONTRIBUTING.md`)](CONTRIBUTING.md)** & **[安全策略 (`SECURITY.md`)](SECURITY.md)** | 开发测试流、只读/Tier A-B 安全边界与漏洞私下报告说明 |
| **[变更记录 (`CHANGELOG.md`)](CHANGELOG.md)** | 关键协议、架构重构与稳定性修复版本记录 |

---

## 许可证（License）

本项目基于 [LICENSE](LICENSE) 开源发布，第三方组件与借鉴规范声明见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES)。
