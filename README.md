# E-DARA (`e-dara-autoresearch`)

E-DARA 是一个**可追溯、证据受限、独立评审驱动的科研设计 Agent 框架**。系统将科研生成与结构约束、文献证据准入、独立多阶段评审、预算账本及断点恢复解耦，目标是在受控成本与严格可信边界内产出经过验证的研究设计（Idea → Method → Proposal → Experiment Plan）。

## 核心架构概览

系统由五层闭环组成（详细模块与协议见 [架构规范](docs/ARCHITECTURE.md)）：

| 层级 | 核心职责 | 关键模块与当前协议 |
| :--- | :--- | :--- |
| **L1 开题与范围约束** | 将用户课题冻结为可审计研究问题、约束与泛化校验义务，防止范围偷换与方案泄漏 | `edara.framework.topic` (`startup-contract/v2`, `minimal-scope-audit/v2`) |
| **L2 文献获取与证据准入** | 多源检索、时间/基准边界过滤、PDF 解析与段落级证据准入；未准入正文不得作为事实依据 | `edara.framework.scout`, `p1a`, `p1b`, `policy/atom_evidence.py` |
| **L3 候选比较与设计监督** | 控制多方向 Idea 生成、比较排序（含未直接引用的主题语料对照）与跨阶段缺陷定位路由 | `research/candidate_comparison.py` (`v2`), `idea_portfolio.py`, `design_oversight.py` (`research-design/v3`), `repair_routing.py` (`v4`) |
| **L4 独立评审与仲裁** | 隔离生成者视野的独立 Rubric 评审、条件继承与冲突仲裁；模型自评不具备晋升权限 | `design/stage_rubrics_v9.py`, `research/reviews.py`, `policy/validation_checkpoints.py` |
| **L5 执行控制、账本与工作台** | 持久 SQLite 事实源、Policy 决策循环、KV 前缀对齐与包压缩、费用账本与断点恢复、Workbench UI | `policy/` (`selection-packet/v7`, `bounded-decision/v2`), `execution/` (`control-cost/v1`), `experiments/`, `ui/` |

## 安装与环境

仓库采用 `pyproject.toml` 管理核心与可选依赖（测试需通过受控工作区入口执行）：

```bash
# 核心与开发测试依赖
pip install -e ".[dev,framework]"

# 按需安装实验桥接、PDF 解析或本地工作台 UI
pip install -e ".[experiments]"
pip install -e ".[pdf]"
pip install -e ".[ui]"
```

## 快速体验与交互式研究工作台（`edara-ui`）

安装核心与工作台依赖后，零参数即可启动本地交互式研究工作台（默认创建并挂载 `./workspaces`，或读取环境变量 `EDARA_DATA_ROOT`）：

```bash
pip install -e ".[dev,framework,ui]"
edara-ui
# 浏览器打开 http://127.0.0.1:8765
```

工作台核心特性：
- **一键模型通道装配与一键开题**：支持阿里云百炼 DashScope、通用 OpenAI 兼容网关及零费用离线演示预设（临时会话 API Key 仅驻留当前进程内存，绝不落盘），自动串联 `bootstrap -> round 1 -> policy` 全链路并保留完整 R1/R2 审计回执。
- **毫秒级响应与实时流**：基于 SQLite 文件头/WAL-SHM 指纹校验缓存、GZip 压缩、前端 Stale-While-Revalidate 瞬时切页与 `/api/events/{run_id}` SSE 实时状态推送。
- **人类可读成果阅读器（Reader View）**：提供 5 阶段可视化进度轨道、排版清晰的分阶段提案与实验计划正文、`0ms` 原文引文溯源抽屉，以及一键导出 Markdown 报告与下游实验系统联调 JSON 契约（`edara.downstream-experiment-handoff/v1`）。

## 常用 CLI 入口

- **离线测试（必须经由 `tools/test_runner.py`）**：
  ```bash
  python tools/test_runner.py run -- tests/framework/ -q
  ```
- **本地研究工作台**：
  ```bash
  edara-ui                                        # 默认读写 ./workspaces（或 EDARA_DATA_ROOT）
  edara-ui --data-root /path/to/data --port 8765  # 挂载多课题根目录
  edara-ui --workspace /path/to/run_dir           # 挂载单个已有课题工作区
  ```
- **Policy 运行、恢复与下游实验联调**：`edara-policy`
  - 只读交付与恢复：`deliver`、`research-round-preview`、`technical-recover`、`plan-authorization-preview`
  - 下游 AutoResearch 实验系统解耦联调（`Idea -> Experiment -> Result Feedback -> Reopen`）：
    ```bash
    edara-policy downstream-export --workspace /path/to/run_dir --output handoff.json
    edara-policy downstream-feedback --workspace /path/to/run_dir --feedback-file feedback.json --idempotency-key fb-001
    ```
- **Benchmark 与实验适配器**：`edara-bench`（支持 `aiib-*`、`ideabench-*` 及 `decomposed_eval` 评估协议）
- **全流程 / 分阶段 CLI**：`edara-flow`、`edara-scout`、`edara-p1a`、`edara-p1b`、`edara-p2`、`edara-p3`、`edara-p4a`、`edara-p4b`

## 配套开源项目

- **[`edara-external-eval`](https://github.com/xixi501/edara-external-eval)**：从 E-DARA L3/L4 提炼出的零侵入 **可信与组合新颖性外挂治理中间件（Trustworthy & Novelty Middleware）**，提供 `govern_proposal()` Python API 与 `edara-mvp govern` CLI，可即插即用挂载于任意科研生成智能体之后。

## 文档导航

| 文档 | 职责 |
| :--- | :--- |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | 五层系统架构、当前协议规范、SQLite 权威状态与包结构说明 |
| [OPERATIONS](docs/OPERATIONS.md) | 配置冻结、Benchmark 运行指南、`unknown`/恢复边界、UI 与性能剖析 |
| [plan](docs/plan.md) | 当前工程定位与后续实证评测 / 能力抽象路线图 |
| [CONTEXT](docs/CONTEXT.md) | 核心架构决策（ADR）、系统硬边界与 Git 历史归档索引 |
| [TASKS](docs/TASKS.md) | 当前里程碑完成态与活跃待办事项 |
| [evaluation/README](evaluation/README.md) | 离线验证、KDD IdeaBench / AIIB 评测协议与保留清单说明 |
| [CHANGELOG](CHANGELOG.md) | 关键版本与协议演进摘要 |
| [CONTRIBUTING](CONTRIBUTING.md) | 代码贡献、测试隔离、打包依赖与 Git 协作规范 |
| [AGENTS](AGENTS.md) | 编码 Agent 在本仓库的工作流与安全边界 |
